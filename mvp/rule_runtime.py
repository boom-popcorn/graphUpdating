"""Conjunctive SWRL subset; type and object-property conclusions on bound individuals."""
import json
import re
from copy import deepcopy
from pathlib import Path


def builtin_rules(ontology):
    baseline = json.loads((Path(__file__).resolve().parents[1] / 'ontology/00/ontology.json').read_text(encoding='utf-8'))
    # Only unchanged baseline definitions inherit built-in execution authority.
    return sorted(rid for rid, rule in baseline.get('rules', {}).items()
                  if ontology.rules.get(rid) == rule)


def compile_rule(rule, ontology):
    swrl = rule.get('swrl', '')
    if swrl.count('->') != 1:
        raise ValueError('Expected one implication')
    def atoms(text):
        result = []
        for part in re.split(r'(?<!\^)\^(?!\^)(?=(?:[^"\\]*(?:\\.[^"\\]*)*"[^"\\]*(?:\\.[^"\\]*)*")*[^"\\]*$)', text):
            match = re.fullmatch(r'\s*([\w:]+)\s*\((.*)\)\s*', part)
            if not match: raise ValueError('Unsupported rule expression')
            name, raw = match.groups()
            args = [a.strip() for a in re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', raw)]
            for arg in args:
                if not arg.startswith('?'):
                    parse_literal(arg)
            result.append((name, args))
        return result
    body, head = map(atoms, swrl.split('->'))
    bound = set()
    predicates = set(ontology.classes) | set(ontology.object_properties) | set(ontology.document.get('dataProperties', {}))
    comparisons = {'swrlb:lessThan', 'swrlb:greaterThan', 'swrlb:equal',
                   'swrlb:lessThanOrEqual', 'swrlb:greaterThanOrEqual',
                   'swrlb:stringEqual', 'swrlb:stringEqualIgnoreCase'}
    for name, args in body:
        if name not in predicates | comparisons: raise ValueError('Unsupported predicate: ' + name)
        if len(args) != (1 if name in ontology.classes else 2): raise ValueError('Invalid arity')
        if name in comparisons:
            if any(a.startswith('?') and a not in bound for a in args): raise ValueError('Unbound comparison')
        else: bound.update(a for a in args if a.startswith('?'))
    for name, args in head:
        if name in ontology.classes:
            if len(args) != 1 or args[0] not in bound:
                raise ValueError('Type conclusions require one bound individual')
        elif name in ontology.object_properties:
            if len(args) != 2 or any(a not in bound for a in args):
                raise ValueError('Relation conclusions require two bound individuals')
        else:
            raise ValueError('Only type and relation conclusions on bound individuals are supported')
    return body, head


def parse_literal(token):
    match = re.fullmatch(r'("(?:[^"\\]|\\.)*")\^\^xsd:(decimal|integer|double|float|boolean|string)', token)
    if match:
        value, datatype = json.loads(match[1]), match[2]
        if datatype == 'string': return value
        if datatype == 'boolean':
            if value not in ('true', 'false', '1', '0'): raise ValueError('Invalid boolean literal')
            return value in ('true', '1')
        if datatype == 'integer': return int(value)
        import math
        number = float(value)
        if not math.isfinite(number): raise ValueError('Non-finite numeric literal')
        return number
    try: return json.loads(token)
    except ValueError: raise ValueError('Unsupported literal: ' + token)


def infer(ontology, graph, plan, active_ids):
    compiled = {rid: compile_rule(ontology.rules[rid], ontology) for rid in active_ids}
    nodes = deepcopy(graph.get('nodes', {}))
    for n in plan.get('createIndividuals', []):
        nodes[n['id']] = {'types': [n['type']], 'properties': n.get('properties', {})}
    for a in plan.get('assertTypes', []):
        nodes.setdefault(a['id'], {'types': [], 'properties': {}})['types'].append(a['type'])
    for update in plan.get('updateProperties', []):
        nodes[update['id']].setdefault('properties', {}).update(update['properties'])
    facts = {}
    def add(name, values):
        bucket = facts.setdefault(name, [])
        if values not in bucket: bucket.append(values)
    for nid, n in nodes.items():
        for typ in ontology.inferred_types(set(n.get('types', []))): add(typ, [nid])
        for key, value in n.get('properties', {}).items(): add(key, [nid, value])
    for r in graph.get('relations', []) + plan.get('assertRelations', []): add(r['p'], [r['s'], r['o']])
    def literal(token, binding):
        if token.startswith('?'): return binding[token]
        return parse_literal(token)
    assertions, relations, hits, proof = [], [], set(), []
    for _ in range(100):
        changed = False
        for rid, (body, head) in compiled.items():
            bindings = [{}]
            for name, args in body:
                next_bindings = []
                for binding in bindings:
                    if name.startswith('swrlb:'):
                        a, b = [literal(t, binding) for t in args]
                        try:
                            ok = {'swrlb:lessThan': lambda: a < b, 'swrlb:greaterThan': lambda: a > b,
                                  'swrlb:lessThanOrEqual': lambda: a <= b,
                                  'swrlb:greaterThanOrEqual': lambda: a >= b,
                                  'swrlb:stringEqual': lambda: isinstance(a,str) and isinstance(b,str) and a == b,
                                  'swrlb:stringEqualIgnoreCase': lambda: isinstance(a,str) and isinstance(b,str) and a.casefold() == b.casefold(),
                                  'swrlb:equal': lambda: type(a) is type(b) and a == b}[name]()
                        except TypeError: ok = False
                        if ok: next_bindings.append(binding)
                    else:
                        for values in facts.get(name, []):
                            candidate = dict(binding)
                            for token, value in zip(args, values):
                                if token.startswith('?') and token not in candidate: candidate[token] = value
                                elif literal(token, candidate) != value: break
                            else: next_bindings.append(candidate)
                bindings = next_bindings
                if len(bindings) > 10000: raise ValueError('Rule binding limit exceeded')
            for binding in bindings:
                hits.add(rid)
                for name, args in head:
                    if name in ontology.classes:
                        nid = binding[args[0]]
                        if nid not in nodes: raise ValueError('Conclusion must reference an existing individual')
                        if [nid] not in facts.get(name, []):
                            changed = True
                            for parent in ontology.inferred_types({name}): add(parent, [nid])
                            assertion = {'id': nid, 'type': name}
                            if assertion not in assertions: assertions.append(assertion)
                            proof.append({'rule': rid, 'assertion': assertion, 'bindings': binding})
                    else:
                        source, target = binding[args[0]], binding[args[1]]
                        if source not in nodes or target not in nodes:
                            raise ValueError('Relation conclusion must reference existing individuals')
                        if [source, target] not in facts.get(name, []):
                            changed = True
                            add(name, [source, target])
                            assertion = {'s': source, 'p': name, 'o': target}
                            if assertion not in relations: relations.append(assertion)
                            proof.append({'rule': rid, 'assertion': assertion, 'bindings': binding})
        if not changed: return {'ruleHits': sorted(hits), 'assertTypes': assertions,
                                'assertRelations': relations, 'proof': proof}
    raise ValueError('Rule inference limit exceeded')
