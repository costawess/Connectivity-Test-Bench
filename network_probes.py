"""Network probes implemented without shell commands or host networking."""
import asyncio
import json
import os
import select
import socket
import statistics
import struct
import threading
import time

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector

from protocol_core import InfrastructureError

MARKER = b'CTBench1'


class PingPermissionError(InfrastructureError):
    pass


def checksum(data):
    if len(data) % 2:
        data += b'\0'
    total = sum(struct.unpack(f'!{len(data)//2}H', data))
    total = (total >> 16)+(total & 0xFFFF)
    return ~(total+(total >> 16)) & 0xFFFF


def echo_packet(family, identifier, sequence, token, size):
    """The token identifies replies even when the kernel replaces the ICMP identifier."""
    payload = (MARKER+token+struct.pack('!H', sequence)).ljust(size, b'\0')
    kind = 8 if family == socket.AF_INET else 128
    header = struct.pack('!BBHHH', kind, 0, 0, identifier, sequence)
    # The kernel calculates the ICMPv6 checksum because it includes IP addresses.
    value = checksum(header+payload) if family == socket.AF_INET else 0
    return struct.pack('!BBHHH', kind, 0, value, identifier, sequence)+payload


def parse_reply(family, data, token, raw):
    """Return (sequence, TTL from a raw IPv4 header), or None for unrelated packets."""
    ttl = None
    if raw and family == socket.AF_INET:
        if len(data) < 20:
            return None
        ttl = data[8]
        data = data[(data[0] & 0x0F)*4:]
    if len(data) < 8+len(MARKER)+len(token)+2:
        return None
    if data[0] != (0 if family == socket.AF_INET else 129):
        return None
    payload = data[8:]
    if payload[:len(MARKER)] != MARKER or payload[len(MARKER):len(MARKER)+len(token)] != token:
        return None
    return struct.unpack_from('!H', payload, len(MARKER)+len(token))[0], ttl


def open_ping_socket(family):
    protocol = socket.IPPROTO_ICMP if family == socket.AF_INET else socket.IPPROTO_ICMPV6
    # A datagram ICMP socket does not need NET_RAW. Use a raw socket only as a fallback.
    for kind in (socket.SOCK_DGRAM, socket.SOCK_RAW):
        try:
            return socket.socket(family, kind, protocol), kind == socket.SOCK_RAW
        except OSError:
            continue
    raise PingPermissionError('ICMP sockets are not allowed in this container. Use a TCP or HTTP probe, '
                              'or allow ping sockets on the host.')


def ping_blocking(family, address, count, spacing, size, timeout, cancelled):
    """Run one burst in a worker thread so event-loop delays do not change RTT values."""
    sock, raw = open_ping_socket(family)
    token, identifier = os.urandom(8), int.from_bytes(os.urandom(2), 'big')
    sent, received, ttl = {}, {}, None
    with sock:
        sock.setblocking(False)
        level, option = (socket.IPPROTO_IP, getattr(socket, 'IP_RECVTTL', None)) \
            if family == socket.AF_INET else \
            (socket.IPPROTO_IPV6, getattr(socket, 'IPV6_RECVHOPLIMIT', None))
        if option is not None:
            try:
                sock.setsockopt(level, option, 1)
            except OSError:
                pass
        started = time.perf_counter()
        deadline, next_send = started+timeout, started
        while not cancelled.is_set():
            now = time.perf_counter()
            if now >= deadline or len(received) == count:
                break
            if len(sent) < count and now >= next_send:
                sequence = len(sent)
                packet = echo_packet(family, identifier, sequence, token, size)
                sent[sequence] = time.perf_counter()
                sock.sendto(packet, address)
                next_send = sent[sequence]+spacing
                continue
            wait_until = min(deadline, next_send) if len(sent) < count else deadline
            readable, _, _ = select.select([sock], [], [], max(0, min(wait_until-now, .2)))
            if not readable:
                continue
            ancillary = []
            if hasattr(sock, 'recvmsg'):
                data, ancillary, _, _ = sock.recvmsg(65535, 256)
            else:
                data = sock.recv(65535)
            arrived = time.perf_counter()
            reply = parse_reply(family, data, token, raw)
            if reply is None or reply[0] not in sent or reply[0] in received:
                continue
            received[reply[0]] = (arrived-sent[reply[0]])*1000
            hops = [struct.unpack('=i', value[:4])[0] for item_level, _, value in ancillary
                    if item_level == level and len(value) >= 4]
            ttl = hops[0] if hops else reply[1] if reply[1] is not None else ttl
    times = [received[sequence] for sequence in sorted(received)]
    changes = [abs(b-a) for a, b in zip(times, times[1:])]
    return dict(
        sent=len(sent), received=len(received),
        loss=100*(len(sent)-len(received))/len(sent) if sent else None,
        mean_ms=statistics.fmean(times) if times else None,
        min_ms=min(times) if times else None, max_ms=max(times) if times else None,
        jitter_ms=statistics.fmean(changes) if changes else None, ttl=ttl,
        replies=[dict(sequence=sequence, rtt_ms=round(received[sequence], 3))
                 for sequence in sorted(received)])


async def resolve(host, timeout):
    """Return ((family, address), all addresses, milliseconds)."""
    started = time.perf_counter()
    async with asyncio.timeout(timeout):
        results = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    elapsed = (time.perf_counter()-started)*1000
    # Docker networks often have no IPv6 route, so prefer IPv4 when both are available.
    results.sort(key=lambda item: item[0] != socket.AF_INET)
    if not results:
        raise OSError('No address was found')
    return (results[0][0], results[0][4]), list(dict.fromkeys(r[4][0] for r in results)), elapsed


async def ping(host, count, spacing_ms, size, timeout):
    started = time.perf_counter()
    (family, address), _, dns_ms = await resolve(host, timeout)
    remaining = max(.1, timeout-(time.perf_counter()-started))
    cancelled = threading.Event()
    try:
        result = await asyncio.to_thread(
            ping_blocking, family, address, count, spacing_ms/1000, size, remaining, cancelled)
    finally:
        cancelled.set()  # Stop the thread when the experiment stops waiting.
    return {**result, 'address': address[0], 'dns_ms': dns_ms}


async def tcp_connect(host, port, timeout):
    started = time.perf_counter()
    (family, address), _, dns_ms = await resolve(host, timeout)
    remaining = max(.1, timeout-(time.perf_counter()-started))
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setblocking(False)
    try:
        target = (address[0], port, *address[2:])
        connecting = time.perf_counter()
        async with asyncio.timeout(remaining):
            await asyncio.get_running_loop().sock_connect(sock, target)
        connect_ms = (time.perf_counter()-connecting)*1000
    except ConnectionRefusedError:
        raise ConnectionRefusedError(
            f'TCP port {port} refused the connection. A network device answered, but the service is '
            'not available.') from None
    finally:
        sock.close()
    return dict(address=address[0], port=port, connect_ms=connect_ms, dns_ms=dns_ms)


async def http_get(url, timeout, max_bytes, verify_tls=True, headers=None):
    """Measure one GET on a new connection. The body is counted and discarded."""
    started = time.perf_counter()
    connector = TCPConnector(force_close=True, use_dns_cache=False)
    async with ClientSession(timeout=ClientTimeout(total=timeout), connector=connector) as session:
        async with session.get(url, allow_redirects=False, ssl=verify_tls,
                               headers={'Accept-Encoding': 'identity', **(headers or {})}) as response:
            first_byte = time.perf_counter()
            size = 0
            async for chunk in response.content.iter_chunked(65536):
                size += len(chunk)
                if size >= max_bytes:
                    break
            finished = time.perf_counter()
            transfer = finished-first_byte
            return dict(
                status=response.status, ttfb_ms=(first_byte-started)*1000,
                total_ms=(finished-started)*1000, bytes=size, truncated=size >= max_bytes,
                # A small response is too short to describe throughput.
                throughput_mbps=size*8/transfer/1e6 if size >= 65536 and transfer > .005 else None)


async def get_json(url, timeout):
    """Read a small JSON document from a device, without redirects or credentials."""
    async with ClientSession(timeout=ClientTimeout(total=timeout)) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status in (401, 403):
                raise PermissionError('The device requires authentication')
            if response.status != 200:
                raise ClientError(f'The device returned HTTP {response.status}')
            data = await response.content.read(262144)
            if not response.content.at_eof():
                raise ClientError('The device response is too large')
            return json.loads(data)
