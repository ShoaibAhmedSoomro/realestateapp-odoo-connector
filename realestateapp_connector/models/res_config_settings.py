# -*- coding: utf-8 -*-
"""One-click enrolment, from inside the customer's own Odoo.

The whole point of this module is that it already knows what a person would otherwise have to go and find:

    web address   ir.config_parameter 'web.base.url'
    database      the cursor's own dbname
    login         the user pressing the button
    API key       res.users.apikeys._generate — no password prompt, because this is trusted server code
    datasets      whether crm.lead exists in THIS instance, rather than assuming it does

That last one is not a nicety. Odoo ships without the CRM app installed, and a connection configured to read
crm.lead on an instance that has no CRM authenticates perfectly and then syncs nothing — a support ticket
that looks like a broken integration. Asking the registry costs one query and removes the whole class.
"""
import json
import logging
import urllib.error
import urllib.request

from odoo import _, api, fields, models

from .reax_nav import PARAM_PREFIX, REAX_NAV_ITEMS
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

# Where the enrolment is posted. Overridable because customers of a self-hosted Osool App have their own
# address; this default is ASICO's own, which is the address every current installation uses.
DEFAULT_ENDPOINT = 'https://osoolapp.ae'
TIMEOUT = 20

PARAM_ENDPOINT = 'realestateapp.endpoint'
PARAM_CONNECTED = 'realestateapp.connected_at'
PARAM_ACCOUNT = 'realestateapp.account'

# Names the key in Account Security, and is how Disconnect finds it again.
KEY_NAME = 'RealEstateApp connector'

# Every dataset Osool App understands, and the Odoo models each one genuinely needs.
#
# Declarative on purpose. The old version hardcoded 'contacts' and appended 'leads' if crm.lead existed,
# which meant adding a dataset required editing three places and forgetting one of them was silent. Here a
# dataset that names a model this database does not have simply does not appear — on the wire or on the
# screen — rather than producing a connection that authenticates perfectly and then syncs nothing.
#
# The keys must match src/lib/connectors/registry.ts in Osool App exactly. A key this side invents is
# dropped by the enrolment route, which is the safe direction, but it will not sync and nobody is told why.
#
#   (key, direction, models that must ALL exist, the sentence a person reads on the screen)
REAX_DATASETS = (
    ('contacts', 'pull', ('res.partner',),
     'Contacts — names, emails and phone numbers from Odoo Contacts.'),
    ('leads', 'pull', ('crm.lead',),
     'CRM leads — opportunities from Odoo CRM, if that app is installed.'),
    ('tenants', 'push', ('res.partner',),
     'Tenants — sent to Odoo as customer contacts.'),
    ('lessors', 'push', ('res.partner',),
     'Landlords — sent as supplier contacts, the side of Odoo that can pay them.'),
    ('lessors_realestate', 'push', ('realestate.lessor',),
     'Landlords — also sent to the Real Estate app in this Odoo, if you have it.'),
    ('vendors', 'push', ('res.partner',),
     'Vendors and contractors — sent to Odoo as supplier contacts.'),
    ('people', 'push', ('res.partner',),
     'Agents, facilitators and property administrators — sent to Odoo as contacts.'),
    # The rent schedule. Listed here so the settings page reports it like every other data set — it was
    # added on the Osool App side after this table was written and was the one push the Odoo end
    # never mentioned. account.move only exists where Accounting is installed, which _reax_present_models
    # already handles: absent, and the row simply is not offered.
    ('invoices', 'push', ('account.move',),
     'Rent schedule — each instalment sent as a customer invoice Odoo can post and reconcile.'),
    ('properties', 'push', ('reax.property',),
     'Properties — the buildings, mirrored under Osool App → Properties.'),
    ('units', 'push', ('reax.unit',),
     'Units — every unit with its occupancy, linked to its building.'),
    ('contracts', 'push', ('reax.contract',),
     'Tenancy contracts — linked to the same contact the rent invoices are raised against.'),
    ('leads', 'push', ('reax.lead',),
     'Leads — the pipeline, under Osool App → Leasing.'),
    ('leasing_requests', 'push', ('reax.leasing.request',),
     'Leasing requests — under Osool App → Leasing.'),
    ('bookings', 'push', ('reax.booking',),
     'Bookings — under Osool App → Leasing.'),
    ('renewals', 'push', ('reax.renewal',),
     'Renewals — linked to their contract.'),
    ('legal', 'push', ('reax.legal.case',),
     'Legal cases — linked to their contract.'),
    ('maintenance', 'push', ('reax.maintenance',),
     'Maintenance tickets — with costs and assignment.'),
    ('amc', 'push', ('reax.amc',),
     'AMC contracts — service agreements per building.'),
    ('assets', 'push', ('reax.asset',),
     'Assets — the equipment register.'),
    ('inspections', 'push', ('reax.inspection',),
     'Move-in / move-out inspections with their clearances.'),
)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    reax_endpoint = fields.Char(
        string='Osool App address',
        config_parameter=PARAM_ENDPOINT,
        default=DEFAULT_ENDPOINT,
        help='Leave this as it is unless you were given a different address.',
    )
    reax_pairing_code = fields.Char(
        string='Pairing code',
        help='Copy this from Connectors in Osool App. It is valid for 30 minutes and can be used once.',
    )
    # Read-only status, so somebody opening this screen can see where they stand without pressing anything.
    reax_connected_at = fields.Char(string='Connected', config_parameter=PARAM_CONNECTED, readonly=True)
    reax_account = fields.Char(string='Connected as', config_parameter=PARAM_ACCOUNT, readonly=True)
    # Computed rather than written into the view, so the list on screen is the same list that goes on the
    # wire. A hand-written list drifts the first time somebody adds a dataset and forgets this file.
    reax_shares = fields.Text(string='What gets shared', compute='_compute_reax_shares', readonly=True)

    # ---- which Osool App modules appear in the menu ------------------------------------
    # One checkbox per menu, stored as an ir.config_parameter so the choice outlives a restart
    # AND a module upgrade. See models/reax_nav.py for why the parameter, not the menu itself,
    # is the source of truth. Default True: a customer who never opens this screen sees the
    # whole app, which is the only safe default for a visibility switch.
    reax_nav_dashboard = fields.Boolean(
        string='Dashboard', default=True,
        help='Show Dashboard in this Odoo’s Osool App menu.')
    reax_nav_properties = fields.Boolean(
        string='Properties', default=True,
        help='Show Properties in this Odoo’s Osool App menu.')
    reax_nav_units = fields.Boolean(
        string='Units', default=True,
        help='Show Units in this Odoo’s Osool App menu.')
    reax_nav_leads = fields.Boolean(
        string='Leads', default=True,
        help='Show Leads in this Odoo’s Osool App menu.')
    reax_nav_requests = fields.Boolean(
        string='Leasing Requests', default=True,
        help='Show Leasing Requests in this Odoo’s Osool App menu.')
    reax_nav_bookings = fields.Boolean(
        string='Bookings', default=True,
        help='Show Bookings in this Odoo’s Osool App menu.')
    reax_nav_contracts = fields.Boolean(
        string='Contracts', default=True,
        help='Show Contracts in this Odoo’s Osool App menu.')
    reax_nav_renewals = fields.Boolean(
        string='Renewals', default=True,
        help='Show Renewals in this Odoo’s Osool App menu.')
    reax_nav_accounts = fields.Boolean(
        string='Accounts', default=True,
        help='Show Accounts in this Odoo’s Osool App menu.')
    reax_nav_legal = fields.Boolean(
        string='Legal Cases', default=True,
        help='Show Legal Cases in this Odoo’s Osool App menu.')
    reax_nav_maintenance = fields.Boolean(
        string='Maintenance', default=True,
        help='Show Maintenance in this Odoo’s Osool App menu.')
    reax_nav_amc = fields.Boolean(
        string='AMC Contracts', default=True,
        help='Show AMC Contracts in this Odoo’s Osool App menu.')
    reax_nav_assets = fields.Boolean(
        string='Assets', default=True,
        help='Show Assets in this Odoo’s Osool App menu.')
    reax_nav_inspections = fields.Boolean(
        string='Inspections', default=True,
        help='Show Inspections in this Odoo’s Osool App menu.')
    reax_nav_contacts = fields.Boolean(
        string='Contacts', default=True,
        help='Show Contacts in this Odoo’s Osool App menu.')
    reax_nav_tenants = fields.Boolean(
        string='Tenants', default=True,
        help='Show Tenants in this Odoo’s Osool App menu.')
    reax_nav_landlords = fields.Boolean(
        string='Landlords', default=True,
        help='Show Landlords in this Odoo’s Osool App menu.')
    reax_nav_vendors = fields.Boolean(
        string='Vendors', default=True,
        help='Show Vendors in this Odoo’s Osool App menu.')
    reax_nav_staff = fields.Boolean(
        string='Staff', default=True,
        help='Show Staff in this Odoo’s Osool App menu.')

    # ---- what this instance can actually offer ----------------------------------------------------
    def _reax_present_models(self):
        """Which of the models we care about exist in THIS database. One query, not one per dataset."""
        wanted = sorted({m for _k, _d, models, _t in REAX_DATASETS for m in models})
        rows = self.env['ir.model'].sudo().search_read([('model', 'in', wanted)], ['model'])
        return {r['model'] for r in rows}

    def _reax_can_use(self, model, operation):
        """Existing is not the same as usable.

        The sync runs as THIS login, over an API key minted for it — so a model the login cannot read (or
        create) is a dataset that will 403 on every single record at run time. Hiding a dataset somebody
        could have served is a far smaller failure than offering one that silently fails all night.

        Odoo 18 renamed check_access_rights() to has_access(); both are handled so this also installs on 17.
        Any surprise counts as 'no' — an access probe must never be the thing that breaks the Settings page.
        """
        model_obj = self.env.get(model)
        if model_obj is None:
            return False
        try:
            if hasattr(model_obj, 'has_access'):
                return bool(model_obj.has_access(operation))
            return bool(model_obj.check_access_rights(operation, raise_exception=False))
        except Exception:      # noqa: BLE001
            return False

    def _reax_offer(self):
        """The datasets this instance can serve, split by direction.

        One source for three consumers: the enrolment payload, the text on the screen, and reax_status().
        They used to be three hand-written lists, which is how a screen ends up promising something the
        code will not send.
        """
        present = self._reax_present_models()
        offer = {'pull': [], 'push': [], 'lines': []}
        for key, direction, models, text in REAX_DATASETS:
            if not all(m in present for m in models):
                continue
            operation = 'read' if direction == 'pull' else 'create'
            if not all(self._reax_can_use(m, operation) for m in models):
                continue
            offer[direction].append(key)
            offer['lines'].append(
                (_('Read from Odoo') if direction == 'pull' else _('Sent to Odoo'), text))
        return offer

    def _reax_datasets(self):
        """Kept as-is for compatibility: Osool App builds before push support read only this list."""
        return self._reax_offer()['pull']

    @api.depends_context('uid')
    def _compute_reax_shares(self):
        for record in self:
            try:
                groups = {}
                for heading, text in record._reax_offer()['lines']:
                    groups.setdefault(heading, []).append(u'  • %s' % text)
                record.reax_shares = u'\n\n'.join(
                    u'%s\n%s' % (heading, u'\n'.join(items)) for heading, items in groups.items()
                ) or _('This Odoo has none of the apps this connector can use.')
            except Exception:      # noqa: BLE001
                # A compute that raises takes down the WHOLE Settings page, for every app, not just ours.
                record.reax_shares = _('Could not work out what this Odoo can share.')

    def _reax_base_url(self):
        url = (self.env['ir.config_parameter'].sudo().get_param('web.base.url') or '').strip().rstrip('/')
        if not url:
            raise UserError(_('This Odoo has no web address configured, so Osool App would not know '
                              'where to reach it. Set it under Settings → Technical → System Parameters '
                              '(web.base.url) and try again.'))
        if url.startswith('http://') and 'localhost' not in url and not url.startswith('http://127.'):
            raise UserError(_('Your Odoo web address is not secure (%s). Osool App will only connect '
                              'over https, because an API key travels on this connection.') % url)
        return url

    # ---- the button -------------------------------------------------------------------------------
    def action_reax_connect(self):
        self.ensure_one()
        code = (self.reax_pairing_code or '').strip()
        if not code:
            raise UserError(_('Paste the pairing code from Osool App first. You will find it under '
                              'Connectors → Odoo → Connect with the Odoo app.'))

        endpoint = (self.reax_endpoint or DEFAULT_ENDPOINT).strip().rstrip('/')
        base_url = self._reax_base_url()
        user = self.env.user

        # The key is minted for the user pressing the button, which is why there is no password prompt:
        # this is trusted server code, not the browser wizard. It is named so it is obvious in Account
        # Security what it belongs to, and revoking it there is a complete disconnect.
        #
        # THREE THINGS HERE ARE LOAD-BEARING, all from base/models/res_users.py:
        #
        #   sudo()  — _check_expiration_date returns early only for a system user. Called as an ordinary
        #             user it refuses a persistent key outright ("The API key must have an expiration
        #             date") and caps any date at the user's group api_key_duration. Odoo's own docstring
        #             says to sudo for a duration beyond the user's privileges. sudo() raises su, NOT the
        #             uid, so _generate still records self.env.user.id — the key belongs to the person
        #             who pressed the button, not to a superuser.
        #   False   — "For a persistent key (infinite duration), no value for expiration date." An
        #             integration key that silently expires is an outage nobody connects to a cause; this
        #             one is revoked deliberately, by Disconnect or in Account Security.
        #   'rpc'   — the scope external calls are checked against (_check_credentials(scope='rpc')). A
        #             NULL scope would work for any RPC; naming it keeps the key to the one job it has.
        #
        # Keys that already exist are noted first: on a Reconnect one of them is the working connection, and
        # a failed attempt must remove only the key it made itself.
        earlier_keys = self.env['res.users.apikeys'].sudo().search([('name', '=', KEY_NAME)]).ids
        try:
            api_key = self.env['res.users.apikeys'].sudo()._generate('rpc', KEY_NAME, False)
        except Exception as exc:      # noqa: BLE001 — Odoo raises several types here
            _logger.warning('Osool App: could not generate an API key: %s', exc)
            raise UserError(_('Odoo would not create an API key for your user. An administrator can allow '
                              'this, or you can create one by hand under My Profile → Account Security '
                              'and connect from Osool App instead.')) from exc

        # COMMIT before the wire. Osool App proves the key by signing in with it the moment the
        # enrolment arrives — from its own connection, which cannot see a row this transaction has not
        # committed. Without this the handshake can only ever fail: the key exists for us and for nobody
        # else, Osool App answers "Odoo rejected the sign-in", the UserError below rolls the key back,
        # and every retry repeats the loop. cr.commit() mid-request is normally a smell; a side effect
        # that an outside party must observe before this transaction ends is the textbook exception.
        # The failure paths below now revoke the key explicitly, because after a commit an exception no
        # longer undoes it.
        self.env.cr.commit()

        def _discard_key():
            try:
                self.env['res.users.apikeys'].sudo().search([
                    ('user_id', '=', user.id), ('name', '=', KEY_NAME), ('id', 'not in', earlier_keys),
                ]).unlink()
                self.env.cr.commit()
            except Exception:      # noqa: BLE001 — cleanup must never mask the real error
                _logger.warning('Osool App: could not discard the API key after a failed enrolment')

        # Both directions on the wire. `datasets` keeps its old meaning — the sets Osool App READS from
        # this Odoo — so an app build that predates push support is unaffected. `push_datasets` is additive:
        # an app that does not know the field ignores it, and an older module that never sends it must be
        # read as "none", never as "everything".
        offer = self._reax_offer()
        payload = {
            'base_url': base_url,
            'db': self.env.cr.dbname,
            'login': user.login,
            'api_key': api_key,
            'datasets': offer['pull'],
            'push_datasets': offer['push'],
            'odoo_version': self.env['ir.module.module'].sudo().search(
                [('name', '=', 'base')], limit=1).latest_version or '',
            'module_version': self.env['ir.module.module'].sudo().search(
                [('name', '=', 'realestateapp_connector')], limit=1).latest_version or '',
        }

        url = '%s/api/connectors/enroll/%s' % (endpoint, code)
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                body = json.loads(response.read().decode('utf-8') or '{}')
        except urllib.error.HTTPError as exc:
            # Osool App answers with a plain sentence for a person; show that rather than a status code.
            detail = ''
            try:
                detail = json.loads(exc.read().decode('utf-8') or '{}').get('error') or ''
            except Exception:      # noqa: BLE001
                pass
            _discard_key()
            raise UserError(detail or _('Osool App refused the connection (error %s).') % exc.code) from exc
        except urllib.error.URLError as exc:
            _discard_key()
            raise UserError(_('Could not reach Osool App at %s. Check the address and that this server '
                              'can make outgoing connections.') % endpoint) from exc

        if not body.get('ok'):
            _discard_key()
            raise UserError(body.get('error') or _('Osool App did not confirm the connection.'))

        params = self.env['ir.config_parameter'].sudo()
        params.set_param(PARAM_CONNECTED, fields.Datetime.to_string(fields.Datetime.now()))
        params.set_param(PARAM_ACCOUNT, user.login)
        params.set_param(PARAM_ENDPOINT, endpoint)

        # Report BOTH halves. Naming only what is read told people their tenants were not being sent when
        # they were — and the app now answers with both lists for exactly this.
        shared = ', '.join(
            (body.get('datasets') or payload['datasets'])
            + (body.get('push_datasets') or payload['push_datasets'])
        ) or _('nothing yet')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _('Connected to Osool App'),
                'message': _('Sharing: %s. You can disconnect here at any time.') % shared,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    # ---- what the connector is doing, on the settings page itself ------------------------------
    # Computed, never stored. These run every time ANYBODY opens Settings — for any app — so they
    # are one cheap query each and every one is wrapped: a compute that raises takes down the whole
    # Settings page, not just this section. The existing _compute_reax_shares learned that already.
    reax_sync_summary = fields.Text(string='Latest synchronisation', compute='_compute_reax_sync',
                                    readonly=True)
    reax_sync_running = fields.Boolean(compute='_compute_reax_sync')
    reax_activity_count = fields.Integer(string='Activity records', compute='_compute_reax_sync',
                                         readonly=True)
    reax_activity_keep_days = fields.Integer(
        string='Keep activity for (days)', default=0,
        config_parameter='realestateapp.activity_keep_days',
        help='0 keeps everything. Any other number is the minimum history Clear Activity Logs will '
             'leave behind — set it if your company must retain a synchronisation audit trail.')

    @api.depends_context('uid')
    def _compute_reax_sync(self):
        for record in self:
            record.reax_sync_summary = ''
            record.reax_sync_running = False
            record.reax_activity_count = 0
            try:
                run = self.env['reax.sync.run'].sudo().search([], order='started_at desc', limit=1)
                record.reax_activity_count = self.env['reax.sync.activity'].sudo().search_count([])
                if not run:
                    record.reax_sync_summary = _('Nothing has synchronised yet.')
                    continue
                record.reax_sync_running = run.state in ('queued', 'preparing', 'running', 'paused')
                # Deliberately no ETA: a run parks between slices, so any rate taken from wall clock
                # is fiction — it was 13x wrong on a measured run. Elapsed and "x of y" are true.
                counted = ('{:,} of {:,}'.format(run.checked, run.total) if run.total
                           else '{:,} processed'.format(run.checked))
                record.reax_sync_summary = '\n'.join([
                    run.doing or dict(run._fields['state'].selection).get(run.state, ''),
                    '%s · %s created · %s updated · %s failed'
                    % (counted, run.created, run.updated, run.failed),
                    'Running for %s · started by %s' % (run.elapsed or '-', run.trigger or '-'),
                ])
            except Exception:      # noqa: BLE001
                # A compute that raises takes down the WHOLE Settings page, for every app.
                record.reax_sync_summary = _('Could not read the synchronisation history.')

    def action_reax_open_syncs(self):
        return self.env['ir.actions.act_window']._for_xml_id(
            'realestateapp_connector.action_reax_sync_runs')

    def action_reax_open_activity(self):
        return self.env['ir.actions.act_window']._for_xml_id(
            'realestateapp_connector.action_reax_sync_activity')

    def action_reax_clear_activity(self):
        """Clears the LOG. Not one property, contract, invoice, cheque or contact is touched."""
        return self.env['reax.sync.activity'].action_reax_clear_activity()

    def get_values(self):
        """Read the nineteen switches from the parameters rather than from Odoo's config_parameter
        plumbing, which cannot store an explicit "off" — see reax_nav._enabled."""
        res = super().get_values()
        nav = self.env['reax.nav']
        for field, _xmlid, _label in REAX_NAV_ITEMS:
            res[field] = nav._enabled(field)
        return res

    def set_values(self):
        """Write 'True'/'False' as literal strings, then make the menus match.

        Not config_parameter=: Odoo's set_param DELETES a row whose value is False, so an unticked
        box would be indistinguishable from one nobody had ever touched — and since absent has to
        mean "show it" (a customer who never opens this screen must see the whole app), unticking
        would silently undo itself on the next load.
        """
        res = super().set_values()
        params = self.env['ir.config_parameter'].sudo()
        for field, _xmlid, _label in REAX_NAV_ITEMS:
            params.set_param(PARAM_PREFIX + field[len('reax_nav_'):],
                             'True' if self[field] else 'False')
        self.env['reax.nav']._apply()
        return res

    def action_reax_nav_all(self):
        """Every module on — the way back from having switched too much off."""
        self.ensure_one()
        params = self.env['ir.config_parameter'].sudo()
        for field, _x, _l in REAX_NAV_ITEMS:
            params.set_param(PARAM_PREFIX + field[len('reax_nav_'):], 'True')
        self.env['reax.nav']._apply()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_reax_disconnect(self):
        """Revoke the key this module made. That is the actual disconnect — not a flag.

        Only the key NAMED by this module is removed, so a key somebody created by hand for another tool is
        left alone. It is looked for across ALL users: the connection belongs to the database, and the
        administrator ending it is often not the one who made it.
        """
        self.ensure_one()
        # sudo() below reaches other people's keys, and any logged-in user can call this method over RPC.
        if not self.env.is_system():
            raise AccessError(_('Only an administrator can disconnect Osool App.'))
        keys = self.env['res.users.apikeys'].sudo().search([('name', '=', KEY_NAME)])
        removed = len(keys)
        keys.unlink()
        # Odoo caches accepted RPC credentials (res.users.check), and deleting a key does not clear that.
        self.env.registry.clear_cache()
        params = self.env['ir.config_parameter'].sudo()
        params.set_param(PARAM_CONNECTED, '')
        params.set_param(PARAM_ACCOUNT, '')
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'warning' if removed else 'info',
                'title': _('Disconnected'),
                'message': (_('%s API key(s) revoked. Osool App can no longer access this Odoo.') % removed
                            if removed else
                            _('There was no key from this app to revoke.')),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    @api.model
    def reax_status(self):
        """Small helper for support: what this instance would send, minus anything secret."""
        offer = self._reax_offer()
        return {
            'base_url': (self.env['ir.config_parameter'].sudo().get_param('web.base.url') or ''),
            'db': self.env.cr.dbname,
            'login': self.env.user.login,
            'datasets': offer['pull'],
            'push_datasets': offer['push'],
        }
