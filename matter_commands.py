"""Discover every advertised Matter command and describe its SDK payload."""
import base64
import inspect
import math
import types
from dataclasses import fields, is_dataclass
from enum import Enum
from functools import lru_cache
from typing import Union, get_args, get_origin, get_type_hints

from chip.clusters import Objects as _clusters  # Populate the SDK cluster registry.
from chip.clusters.ClusterObjects import ALL_CLUSTERS
from chip.clusters.Types import Nullable
from chip.tlv import uint, float32

SDK_VERSION = '2025.7.0'


def value_schema(value_type, depth=0):
    if depth > 12:
        return {'kind': 'json'}
    args = get_args(value_type)
    if get_origin(value_type) in (Union, types.UnionType):
        optional = type(None) in args
        nullable = Nullable in args
        concrete = [t for t in args if t not in (type(None), Nullable)]
        result = value_schema(concrete[0], depth+1) if len(concrete) == 1 else {'kind': 'json'}
        return {**result, 'optional': optional, 'nullable': optional or nullable}
    if get_origin(value_type) is list:
        return {'kind': 'array', 'items': value_schema(args[0], depth+1)}
    if value_type in (int, uint):
        return {'kind': 'integer', **({'minimum': 0} if value_type is uint else {})}
    if value_type in (float, float32):
        return {'kind': 'number'}
    if value_type is bool:
        return {'kind': 'boolean'}
    if value_type is bytes:
        return {'kind': 'bytes', 'encoding': 'base64'}
    if value_type is str:
        return {'kind': 'string'}
    if inspect.isclass(value_type) and issubclass(value_type, Enum):
        return {'kind': 'enum', 'values': [{'name': item.name, 'value': int(item.value)} for item in value_type]}
    if is_dataclass(value_type):
        hints = get_type_hints(value_type)
        return {'kind': 'object', 'fields': [
            {'name': f.name, **value_schema(hints[f.name], depth+1)} for f in fields(value_type)]}
    return {'kind': 'json'}


@lru_cache(maxsize=None)
def cluster_commands(cluster_id):
    cluster = ALL_CLUSTERS.get(cluster_id)
    if not cluster or not hasattr(cluster, 'Commands'):
        return {}
    result = {}
    for name in dir(cluster.Commands):
        command = getattr(cluster.Commands, name)
        if not inspect.isclass(command) or not getattr(command, 'is_client', False):
            continue
        result[command.command_id] = {
            'id': command.command_id, 'name': name,
            'timed': bool(command.must_use_timed_invoke),
            'schema': value_schema(command),
        }
    return result


def cluster_pairs(attributes):
    pairs = set()
    for path, value in attributes.items():
        parts = path.split('/')
        if len(parts) != 3 or not all(p.isdecimal() for p in parts):
            continue
        endpoint, cluster, attribute = map(int, parts)
        pairs.add((endpoint, cluster))
        if cluster == 29 and attribute == 1 and isinstance(value, list):
            pairs.update((endpoint, c) for c in value if type(c) is int)
    return sorted(pairs)


def catalog(attributes):
    result = []
    for endpoint, cluster_id in cluster_pairs(attributes):
        cluster = ALL_CLUSTERS.get(cluster_id)
        known = cluster_commands(cluster_id)
        accepted = attributes.get(f'{endpoint}/{cluster_id}/65529')
        accepted = accepted if isinstance(accepted, list) and all(type(i) is int for i in accepted) else None
        generated = attributes.get(f'{endpoint}/{cluster_id}/65528')
        ids = sorted(set(accepted if accepted is not None else known))
        commands = [{**known.get(command_id, {
            'id': command_id, 'name': None, 'timed': False, 'schema': None}),
            'advertised': accepted is not None} for command_id in ids]
        result.append({
            'endpoint': endpoint, 'cluster_id': cluster_id,
            'name': cluster.__name__ if cluster else f'Cluster 0x{cluster_id:08X}',
            'accepted_known': accepted is not None, 'commands': commands,
            'generated_responses': generated if isinstance(generated, list) else [],
        })
    return result


def validate_payload(schema, value, path='payload'):
    if value is None:
        if schema.get('nullable'):
            return None
        raise ValueError(f'{path}: null is not allowed')
    kind = schema['kind']
    if kind == 'object':
        if not isinstance(value, dict):
            raise ValueError(f'{path}: expected a JSON object')
        definitions = {f['name']: f for f in schema['fields']}
        unknown = set(value) - definitions.keys()
        if unknown:
            raise ValueError(f'{path}: unknown fields: {", ".join(sorted(unknown))}')
        result = {}
        for name, definition in definitions.items():
            if name not in value:
                if definition.get('optional'):
                    continue
                raise ValueError(f'{path}.{name}: required')
            result[name] = validate_payload(definition, value[name], f'{path}.{name}')
        return result
    if kind == 'array':
        if not isinstance(value, list):
            raise ValueError(f'{path}: expected a JSON array')
        return [validate_payload(schema['items'], item, f'{path}[{i}]') for i, item in enumerate(value)]
    if kind in ('integer', 'enum'):
        if isinstance(value, str) and value.lstrip('-').isdecimal():
            value = int(value)
        if type(value) is not int:
            raise ValueError(f'{path}: expected an integer (use a decimal string for large IDs)')
        if 'minimum' in schema and value < schema['minimum']:
            raise ValueError(f'{path}: minimum is {schema["minimum"]}')
        if kind == 'enum' and value not in [item['value'] for item in schema['values']]:
            raise ValueError(f'{path}: choose one of the listed enum values')
    elif kind == 'number':
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f'{path}: expected a finite number')
    elif kind == 'boolean' and type(value) is not bool:
        raise ValueError(f'{path}: expected true or false')
    elif kind in ('string', 'bytes'):
        if not isinstance(value, str):
            raise ValueError(f'{path}: expected a string')
        if kind == 'bytes':
            try:
                base64.b64decode(value, validate=True)
            except Exception:
                raise ValueError(f'{path}: expected base64-encoded bytes') from None
    return value
