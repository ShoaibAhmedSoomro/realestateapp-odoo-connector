# Osool Odoo Connector — free Odoo app

One-click enrolment for the Odoo connector, which syncs both ways between Osool App and Odoo. Free, LGPL-3,
no paid tier.

## Why this exists

Connecting Odoo by hand means an administrator finds four things and copies them between two browser tabs:

| Field | Where they have to look |
|---|---|
| Web address | obvious |
| **Database name** | not shown anywhere in the UI; `db.list` is disabled on most production instances |
| Login | obvious |
| **API key** | My Profile → Account Security → New API Key, confirmed with their password, shown once |

Then they pick which datasets to sync — and if they pick CRM on an instance without the CRM app installed,
the connection authenticates successfully and syncs nothing.

This app runs *inside* their Odoo, so it already knows all of it. The customer pastes one short pairing code
and presses Connect.

## The flow

```
Osool App  →  Connectors → Odoo → Get a pairing code        (30 min, single use)
Odoo           →  Settings → Osool Odoo Connector → paste → Connect
                     ├─ reads web.base.url, cr.dbname, env.user.login
                     ├─ checks which models exist and what this login may do → offers only those datasets
                     ├─ mints its own API key (sudo, persistent, scope 'rpc')
                     └─ POST /api/connectors/enroll/<code>
Osool App  →  authenticates against that Odoo for real, then stores it
```

Nothing is marked connected on the module's word: the server proves the credentials against the customer's
own instance before writing anything. See `src/pages/api/connectors/enroll/[code].ts`.

## What it syncs

**From Odoo to Osool App:** contacts, and CRM leads if the CRM app is installed.

**From Osool App to Odoo:**

| Data | Where it goes in Odoo |
|---|---|
| Tenants, landlords, vendors, agents and staff | Contacts |
| Rent schedule | Customer invoices, if Accounting is installed |
| Properties, units, contracts, leads, leasing requests, bookings, renewals, legal cases, maintenance, AMC contracts, assets, inspections | The connector's own **Osool App** menu |

The connector offers only the datasets this Odoo has the models for and this login is allowed to use. The
settings screen lists them under *What gets shared*. The full list is `REAX_DATASETS` in
`realestateapp_connector/models/res_config_settings.py`.

## What to know before connecting

- **No password is used or sent.** The module generates an API key; the customer's password never leaves Odoo.
- **It writes to Odoo.** Osool App creates and updates contacts, invoices and the connector's own records,
  using the permissions of the user who pressed Connect.
- **It adds its own models, tables and menus.** Each menu can be hidden from the settings screen.
- **Disconnect revokes the API key**, which stops access. Any administrator can press it, whoever
  connected. Contacts and invoices already sent stay in Odoo.

## Hosting support — read this before promising it to a customer

Odoo Online (the `*.odoo.com` SaaS) **cannot install third-party modules at all**. Its "Import Module" accepts
XML and static assets only, no Python. So this app works on:

| Hosting | Works? |
|---|---|
| Self-hosted / on-premise | Yes |
| Odoo.sh | Yes |
| Odoo Online (SaaS) | **No** — those customers use the manual form |

The manual credential form stays in the product for exactly that reason. It is not legacy.

## Installing it (customer side)

1. Copy `realestateapp_connector/` and `realestateapp_connector_account/` into the instance's addons path. The
   second one adds the rent invoice screens, and installs itself when both the connector and Accounting are
   present.
2. Restart Odoo, then Apps → Update Apps List.
3. Search "Osool Odoo Connector", press Install.
4. Settings → Osool Odoo Connector → paste the pairing code → Connect.

## Odoo version support

Built and verified against **Odoo 18.0**. The version-sensitive parts, if you port it:

- `res.users.apikeys._generate(scope, name, expiration_date)` — three positional args in 17/18. It **must**
  be called via `.sudo()` for a persistent key: `_check_expiration_date` refuses a falsy date for a
  non-system user and caps any date at the user's group `api_key_duration`. `sudo()` raises `su` but not the
  uid, so the key still belongs to the user who pressed the button.
- The settings view uses the `<app>` / `<block>` / `<setting>` widgets and `invisible="..."` expressions,
  which are 17+ syntax. On 16 and older this needs `attrs="..."` and a plain `<div>` layout.

## Before submitting to apps.odoo.com

The icon, banner and listing page are in `realestateapp_connector/static/description/`, and the manifest already
points to the banner.

Store terms worth knowing: your listed price must be the lowest anywhere, and Odoo keeps 30% of paid sales.
Neither applies while this stays free — and distributing the folder yourself needs no listing at all, which
is the faster way to get the first customers onto it.

## Tests

`scripts/odoo-enroll-check.ts`, in the Osool App repository, covers the server half: cross-tenant isolation,
replay, expiry, refusal of unproven credentials, and that the key never appears in any response. It runs a
stub Odoo on localhost for the success path, so no real credential exists anywhere in the suite.

These run without Odoo:

- `python realestateapp_connector/tests/check_nav.py` checks the menu switches.
- `python realestateapp_connector/tests/check_disconnect.py` checks who can disconnect, and what it revokes.
- `python realestateapp_connector/tests/check_reconnect.py` checks that a failed Reconnect keeps the working key.
