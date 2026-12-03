"""Matter Server event stream; no subscription configuration or device commands."""
import asyncio, json, uuid
from aiohttp import ClientSession, ClientTimeout
class MatterReportListener:
    def __init__(self,url,on_attribute,on_state,on_event=None):
        self.url=url;self.on_attribute=on_attribute;self.on_state=on_state;self.on_event=on_event
    async def run(self):
        delay=1
        while True:
            try:
                async with ClientSession(timeout=ClientTimeout(total=None,sock_connect=10)) as client:
                    async with client.ws_connect(self.url,heartbeat=30) as ws:
                        mid=uuid.uuid4().hex
                        await ws.send_json(dict(message_id=mid,command='start_listening',args={}))
                        async for message in ws:
                            if message.type.name!='TEXT':continue
                            data=json.loads(message.data)
                            if data.get('message_id')==mid:
                                if 'error_code' in data:raise RuntimeError(data.get('details','Event listening rejected'))
                                await self.on_state('connected','Listening to existing Matter Server reports; initial cache dump is not a new measurement')
                                delay=1
                            elif data.get('event')=='attribute_updated':
                                payload=data.get('data')
                                if isinstance(payload,(list,tuple)) and len(payload)==3:
                                    await self.on_attribute(str(payload[0]),str(payload[1]),payload[2])
                            elif data.get('event')=='node_event' and self.on_event and isinstance(data.get('data'),dict):
                                await self.on_event(data['data'])
                            elif data.get('event')=='server_shutdown':raise RuntimeError('Matter Server shutdown')
                        raise RuntimeError('Matter event stream closed')
            except asyncio.CancelledError:raise
            except Exception as error:
                await self.on_state('temporarily_unavailable',str(error) or type(error).__name__)
                await asyncio.sleep(delay);delay=min(30,delay*2)
