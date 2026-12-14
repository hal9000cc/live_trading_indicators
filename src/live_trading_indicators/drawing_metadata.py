"""Declarations of potential indicator outputs and their drawing layers."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Optional, Tuple

import numpy as np


# Role order is fixed by kind, independently of the insertion order of layer keys.
LAYER_ROLES = {
    'line': {'field': 1},
    'bars': {'field': 1},
    'cloud': {'a': 1, 'b': 1},
    'candles': {'open': 1, 'high': 1, 'low': 1, 'close': 1},
    'volume_clusters': {'edges': 2, 'weights': 2, 'peak': 1},
    'bar_level': {'field': 1},
    'level': {},
    'axis_limits': {},
}


def layer_roles(layer):
    """A line names either one series or an ordered high/low pair."""
    if layer['kind'] == 'line' and 'field' not in layer:
        return {'high': 1, 'low': 1}
    return LAYER_ROLES[layer['kind']]


@dataclass(frozen=True)
class Output:
    unit: Optional[str] = None
    scale: Optional[str] = None
    bounds: Optional[Tuple[Optional[float], Optional[float]]] = None
    source_parameter: Optional[str] = None
    legacy_type: Optional[str] = None

    def legacy(self, name):
        # Some historical schemas say "price" even for a selected volume input.
        # Keep that schema while describe() resolves the actual input's units.
        if self.source_parameter is not None and self.legacy_type is None:
            return {'name': name, 'type': 'as_source', 'range': 'as_source'}

        legacy_type = self.legacy_type or ('price' if self.unit == 'price' else 'none')
        bounds = dict(zip(('min', 'max'), self.bounds)) if self.bounds is not None else None
        return {'name': name, 'type': legacy_type, 'range': bounds}

    def describe(self, rank, parameters):
        output = self
        source_field = None
        if self.source_parameter is not None:
            source_field = parameters.get(self.source_parameter)
            output = OHLCV_OUTPUTS.get(source_field, UNDECLARED_OUTPUT)

        bounds = list(output.bounds) if output.bounds is not None else None
        hint = {'rank': rank, 'unit': output.unit, 'scale': output.scale, 'range': bounds}
        if isinstance(source_field, str):
            hint['source_field'] = source_field
        return hint


UNDECLARED_OUTPUT = Output()


def _identity(layer):
    kind = layer['kind']
    if kind == 'level':
        return kind, layer['scale'], layer['value']
    if kind == 'axis_limits':
        return kind, layer['scale']
    return kind, *(layer[role] for role in layer_roles(layer))


class DrawingDeclaration:
    """Project potential outputs onto the numeric arrays of a calculated result."""

    def __init__(self, outputs, layers=()):
        self._outputs = dict(outputs)
        self._layers = tuple(deepcopy(layer) for layer in layers)
        json.dumps([self._layers, [output.describe(1, {}) for output in self._outputs.values()]], allow_nan=False)

        counts = Counter(_identity(layer) for layer in self._layers)
        ids = set()
        for layer in self._layers:
            fields = [layer[role] for role in layer_roles(layer)]
            if 'smooth_of' in layer:
                fields.append(layer['smooth_of'])
            if set(fields).difference(self._outputs):
                raise ValueError(f'Undeclared drawing fields in {layer!r}')

            layer_id = layer.get('id')
            if layer_id is None and 'id' not in layer and counts[_identity(layer)] == 1:
                continue
            if not isinstance(layer_id, str) or not layer_id or layer_id in ids:
                raise ValueError(f'Drawing layer requires a unique nonempty id: {layer!r}')
            ids.add(layer_id)

    def output_series(self):
        return tuple(output.legacy(name) for name, output in self._outputs.items())

    def declared_outputs(self):
        """Declared potential outputs, keyed by series name in declaration order."""
        return dict(self._outputs)

    def field_ranks(self):
        """Axis count a drawing requires for each field; a matrix role needs two axes."""
        ranks = {}
        for layer in self._layers:
            for role, rank in layer_roles(layer).items():
                name = layer[role]
                if rank > ranks.get(name, 1):
                    ranks[name] = rank
        return ranks

    def project(self, data):
        time_len = len(data['time'])
        parameters = data.get('parameters', {})
        series = {}
        for name, values in data.items():
            if (name != 'time' and isinstance(values, np.ndarray) and values.ndim in (1, 2)
                    and len(values) == time_len and values.dtype.kind in 'iufc'):
                series[name] = self._outputs.get(name, UNDECLARED_OUTPUT).describe(values.ndim, parameters)

        layers = []
        for layer in self._layers:
            roles = layer_roles(layer)
            if any(series.get(layer[role], {}).get('rank') != rank for role, rank in roles.items()):
                continue
            if 'smooth_of' in layer and layer['smooth_of'] not in series:
                continue
            layers.append(deepcopy(layer))
        return {'schema_version': 1, 'series': series, 'layers': layers}


PRICE_OUTPUT = Output(unit='price', scale='price')
OHLCV_OUTPUTS = {
    **dict.fromkeys(('open', 'high', 'low', 'close'), PRICE_OUTPUT),
    'volume': Output(unit='volume', scale='volume'),
}
OHLCV_LAYERS = (
    {'kind': 'candles', 'open': 'open', 'high': 'high', 'low': 'low', 'close': 'close'},
    {'kind': 'bars', 'field': 'volume'},
)
OHLCV_DRAWING = DrawingDeclaration(OHLCV_OUTPUTS, OHLCV_LAYERS)
UNDECLARED_DRAWING = DrawingDeclaration({})
