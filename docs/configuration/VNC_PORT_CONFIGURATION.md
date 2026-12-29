# VNC Port Configuration Guide

AutoBot serves its remote desktop over VNC. A browser reaches it through noVNC, a web page that connects to the
VNC server through websockify. This page lists the ports involved and where each one is set.

## The three ports

| Port | Setting | Default | What listens there |
|------|---------|---------|--------------------|
| noVNC | `AUTOBOT_VNC_PORT` | `6080` | websockify, which serves the noVNC page and forwards to the VNC server |
| Raw VNC | `AUTOBOT_VNC_SERVER_PORT` | `5901` | The VNC server itself (RFB protocol) |
| Raw VNC base | `AUTOBOT_VNC_BASE_PORT` | `5900` | Nothing. X display `N` listens on this port plus `N`, so display `:1` is `5901` |

These settings tell AutoBot's own programs which ports to use. They do not configure the VNC role, which has its own
variables (see below): `AUTOBOT_VNC_BASE_PORT` does not move the port that the role's desktop listens on.

`PortConfig` in `autobot_shared/ssot_config.py` defines them as `vnc`, `vnc_server` and `vnc_base`. Shell scripts
get `AUTOBOT_VNC_PORT` and `AUTOBOT_VNC_SERVER_PORT` from `autobot-infrastructure/shared/scripts/lib/ssot-config.sh`.

The path of the noVNC page is `AUTOBOT_VNC_CLIENT_PATH` (default `/vnc.html`).

## Login methods

`AUTOBOT_VNC_SECURITY_TYPES` (default `VncAuth,TLSVnc`) is the list a VNC server is started with. The backend, the shell
scripts and the VNC role all read it. It must name `VncAuth`. With a list that has a method without a
password, no server is started: the backend, the scripts and the role each check it first. The role adds `X509Vnc`, because it installs the certificate that method needs. `VNC_SECURITY_TYPE` on the
control node replaces the role's whole list.

The role reads both variables on the control node, not from the node's `.env`. To change the list everywhere, set
`AUTOBOT_VNC_SECURITY_TYPES` in both places.

## Usage in code

```python
from autobot_shared.ssot_config import config

# noVNC on the browser host
browser_vnc = config.browser_vnc_url

# noVNC on the backend host
desktop_vnc = config.vnc_url
```

Both URLs are built from the host, `AUTOBOT_VNC_PORT` and `AUTOBOT_VNC_CLIENT_PATH`. Do not write a VNC port as a
number in code.

## How the desktop is deployed

The Ansible role `autobot-slm-backend/ansible/roles/vnc` installs the VNC server, noVNC and websockify on every node
that has the `vnc` role or is in the `vnc_nodes` inventory group. It does not read the `AUTOBOT_VNC_*` port settings.
Its own variables are:

| Role variable | Environment variable on the control node | Default |
|---------------|------------------------------------------|---------|
| `vnc_display` | `VNC_DISPLAY` | `1` |
| `vnc_geometry` | `VNC_GEOMETRY` | `1920x1080` |
| `vnc_depth` | `VNC_DEPTH` | `24` |
| `websockify_port` | `WEBSOCKIFY_PORT` | `6080` (`novnc_port`) |
| `websockify_enabled` | `WEBSOCKIFY_ENABLED` | `true` |

- The raw VNC port follows the display: `vnc_rfb_port` is `vnc_rfb_base_port` (5900) plus `vnc_display`.
- `novnc_port` and `vnc_rfb_base_port` are set once, in `inventory/group_vars/all.yml`.
- websockify accepts TLS connections only, with the node's own certificate.
- `tasks/firewall.yml` opens both ports to the internal subnet only, and `tasks/verify.yml` checks that both answer.
  The role's main tasks run neither. `provision-fleet-roles.yml` runs both after the role, `bootstrap-node.yml` and
  `deploy-full.yml` open the ports, and `health-check.yml` runs the check.

## Where the backend finds the desktop

The backend asks the SLM for the registered desktop. The host and the web port always come from there. The raw VNC
port does too, and `AUTOBOT_VNC_SERVER_PORT` is used only when the registration has none.

The role registers a node once, when the SLM has no VNC credential for it and the run knows the node's SLM id. It does
not change an existing registration. After you change `WEBSOCKIFY_PORT`, `VNC_DISPLAY` or the base port, compare the
registration with the new ports and correct it through the SLM's API, signed in as an administrator:

- `GET /api/nodes/<node id>/vnc-credentials` shows the credential's id, `port` (websockify) and `vnc_port` (raw VNC).
- `PATCH /api/vnc/credentials/<credential id>` changes them.

Changing `AUTOBOT_VNC_PORT` alone does not change a registered port.

Also set `AUTOBOT_VNC_SERVER_PORT` and `AUTOBOT_VNC_PORT` to match, for the scripts and checks that read them.

Set `AUTOBOT_VNC_SERVER_HOST` to the node that has the desktop. It defaults to the backend host, and `deploy.sh` and
`utils/health-check.sh` use it to show and check the raw VNC port.

## The browser host without the role

`autobot-infrastructure/shared/scripts/setup_browser_vnc.sh` starts the VNC server and websockify by hand.
`autobot-infrastructure/shared/scripts/infrastructure/deploy_browser_vnc_services.sh` installs them as systemd
services. Both read `AUTOBOT_VNC_PORT` and `AUTOBOT_VNC_SERVER_PORT`.

## Troubleshooting

```bash
# Is anything listening on the default ports?
ss -tln | grep -E ':(5901|6080)\b'

# Service logs on a node with the vnc role
journalctl -u vnc-server -u vnc-websockify -n 50

# Service logs on a browser host set up with deploy_browser_vnc_services.sh
journalctl -u browser-vnc -u browser-vnc-websockify -n 50
```

- **The page does not load:** check that websockify runs and that you use `https` on a node with the `vnc` role.
- **The page loads but does not connect:** check that the VNC server listens on `vnc_rfb_base_port` (5900 unless your
  inventory changes it) plus the display number, and that the port registered in the SLM is the one websockify uses.
- **Connection refused from another machine:** check that it is in the subnet the firewall rule allows.
