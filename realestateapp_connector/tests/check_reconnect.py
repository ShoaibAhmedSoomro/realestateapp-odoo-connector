# -*- coding: utf-8 -*-
"""A failed Reconnect must not break the connection that is already working.

    python realestateapp_connector/tests/check_reconnect.py

Runnable without Odoo. Cleaning up after a refused pairing code used to delete every key the user had from
this app, including the one Osool App was still syncing with.
"""
import ast
import io
import json
import logging
import os
import sys
import textwrap
import urllib.error
from types import SimpleNamespace as Obj

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, '..', 'models', 'res_config_settings.py')
src = open(SRC, encoding='utf-8').read()
method = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == 'action_reax_connect')
NAME = 'RealEstateApp connector'


class UserError(Exception):
    pass


class Keys(list):
    """Just enough of res.users.apikeys: rows with an id, a user and a name."""
    def __init__(self, rows, store=None):
        super().__init__(rows)
        self.store = self if store is None else store

    ids = property(lambda self: [r['id'] for r in self])

    def sudo(self):
        return self

    def search(self, domain, **_kw):
        test = {'=': lambda a, b: a == b, 'not in': lambda a, b: a not in b}
        return Keys([r for r in self if all(test[op](r[f], v) for f, op, v in domain)], self.store)

    def unlink(self):
        for row in list(self):
            self.store.remove(row)

    def _generate(self, _scope, name, _expires):
        self.append({'id': max(self.ids, default=0) + 1, 'user_id': 1, 'name': name})
        return 'secret'


def connect(answer):
    """Press Reconnect with a working key (id 1) in place; `answer` is what Osool App does."""
    keys = Keys([{'id': 1, 'user_id': 1, 'name': NAME}])
    anything = Obj(sudo=lambda: anything, search=lambda *_a, **_k: Obj(latest_version='18.0'),
                   set_param=lambda *_a: None)

    class Env(dict):
        user = Obj(id=1, login='admin')
        cr = Obj(commit=lambda: None, dbname='db')

    def urlopen(_request, timeout):
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    fake = Obj(ensure_one=lambda: None, reax_pairing_code='CODE', reax_endpoint='https://example.test',
               _reax_base_url=lambda: 'https://odoo.test', _reax_offer=lambda: {'pull': ['contacts'], 'push': []},
               env=Env({'res.users.apikeys': keys, 'ir.module.module': anything, 'ir.config_parameter': anything}))
    ns = {'_': lambda s: s, 'UserError': UserError, 'KEY_NAME': NAME, 'json': json, 'TIMEOUT': 1,
          'DEFAULT_ENDPOINT': '', 'PARAM_CONNECTED': 'c', 'PARAM_ACCOUNT': 'a', 'PARAM_ENDPOINT': 'e',
          '_logger': logging.getLogger('check'), 'fields': Obj(Datetime=Obj(now=lambda: 0, to_string=str)),
          'urllib': Obj(error=urllib.error, request=Obj(Request=lambda *_a, **_k: None, urlopen=urlopen))}
    exec(compile(textwrap.dedent(ast.get_source_segment(src, method)), SRC, 'exec'), ns)  # noqa: S102 — our own file
    try:
        ns['action_reax_connect'](fake)
        return keys.ids, False
    except UserError:
        return keys.ids, True


expired = urllib.error.HTTPError('u', 410, 'Gone', {}, io.BytesIO(b'{"error": "That code has expired."}'))
CASES = [
    ('an expired code', expired, ([1], True)),
    ('Osool App unreachable', urllib.error.URLError('down'), ([1], True)),
    ('Osool App not confirming', {'ok': False}, ([1], True)),
    ('a successful reconnect', {'ok': True}, ([1, 2], False)),
]
fails = 0
for label, answer, want in CASES:
    got = connect(answer)
    print('  %s  %s: keys left %s' % ('PASS' if got == want else 'FAIL', label, got[0]))
    fails += got != want

print('\n%d failed' % fails)
sys.exit(1 if fails else 0)
