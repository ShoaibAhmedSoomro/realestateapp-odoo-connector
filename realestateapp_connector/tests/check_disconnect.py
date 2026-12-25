# -*- coding: utf-8 -*-
"""Disconnect must cut off access whichever administrator presses it.

    python realestateapp_connector/tests/check_disconnect.py

Runnable without Odoo. It used to look only for the key of the person pressing the button, so a second
administrator was told "Disconnected" while the first one's key went on working.
"""
import ast
import os
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, '..', 'models', 'res_config_settings.py')
src = open(SRC, encoding='utf-8').read()
method = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == 'action_reax_disconnect')


class AccessError(Exception):
    pass


ns = {'_': lambda s: s, 'AccessError': AccessError, 'KEY_NAME': 'RealEstateApp connector',
      'PARAM_CONNECTED': 'connected', 'PARAM_ACCOUNT': 'account'}
exec(compile(textwrap.dedent(ast.get_source_segment(src, method)), SRC, 'exec'), ns)  # noqa: S102 — our own file


class Keys(list):
    """Just enough of res.users.apikeys: (user_id, name) rows, a search and an unlink."""
    def __init__(self, rows, store=None):
        super().__init__(rows)
        self.store = self if store is None else store

    def sudo(self):
        return self

    def search(self, domain):
        at = {'user_id': 0, 'name': 1}
        return Keys([r for r in self if all(r[at[f]] == v for f, _op, v in domain)], self.store)

    def unlink(self):
        for row in list(self):
            self.store.remove(row)


class Params(dict):
    def sudo(self):
        return self

    def set_param(self, key, value):
        self[key] = value


class Env(dict):
    def __init__(self, keys, system):
        super().__init__({'res.users.apikeys': keys, 'ir.config_parameter': Params(connected='x', account='x')})
        self.system, self.cleared, self.registry = system, 0, self
        self.user = type('User', (), {'id': 2})()

    def is_system(self):
        return self.system

    def clear_cache(self):
        self.cleared += 1


class Settings:
    def __init__(self, env):
        self.env = env

    def ensure_one(self):
        pass


ALICE, OTHER_TOOL = (1, 'RealEstateApp connector'), (1, 'Some other tool')
fails = 0


def check(label, okay):
    global fails
    print('  %s  %s' % ('PASS' if okay else 'FAIL', label))
    fails += not okay


env = Env(Keys([ALICE, OTHER_TOOL]), system=True)          # user 2 presses it; user 1 connected
ns['action_reax_disconnect'](Settings(env))
check("another administrator's Disconnect revokes the key", ALICE not in env['res.users.apikeys'])
check('keys made for other tools are left alone', OTHER_TOOL in env['res.users.apikeys'])
check("Odoo's cache of accepted keys is cleared", env.cleared == 1)
check('the screen goes back to not connected', env['ir.config_parameter']['connected'] == '')

env = Env(Keys([ALICE]), system=False)
try:
    ns['action_reax_disconnect'](Settings(env))
    refused = False
except AccessError:
    refused = True
check('a non-administrator is refused, and no key is touched', refused and ALICE in env['res.users.apikeys'])

print('\n%d failed' % fails)
sys.exit(1 if fails else 0)
