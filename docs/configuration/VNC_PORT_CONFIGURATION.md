# VNC Port Configuration Guide

AutoBot serves its remote desktop over VNC. A browser reaches it through noVNC, a web page that connects to the
VNC server through websockify. This page lists the ports involved and where each one is set.

## The three ports

| Port | Setting | Default | What listens there |
|------|---------|---------|--------------------|
| noVNC | `AUTOBOT_VNC_PORT` | `6080` | websockify, which serves the noVNC page and forwards to the VNC server |
| Raw VNC | `AUTOBOT_VNC_SERVER_PORT` | `5901` | The VNC server itself (RFB protocol) |
| Raw VNC base | `AUTOBOT_VNC_BASE_PORT` | `5900` | Nothing. X display `N` listens on this port plus `N`, so display `:1` is `5901` |

`PortConfig` in `autobot_shared/ssot_config.py` defines them as `vnc`, `vnc_server` and `vnc_base`. Shell scripts
get `AUTOBOT_VNC_PORT` and `AUTOBOT_VNC_SERVER_PORT` from `autobot-infrastructure/shared/scripts/lib/ssot-config.sh`.

The path of the noVNC page is `AUTOBOT_VNC_CLIENT_PATH` (default `/vnc.html`).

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
| `websockify_port` | `WEBSOCKIFY_PORT` | `6080` |
| `websockify_enabled` | `WEBSOCKIFY_ENABLED` | `true` |

- The raw VNC port follows the display: `vnc_rfb_port` is 5900 plus `vnc_display`.
- websockify accepts TLS connections only, with the node's own certificate.
- The firewall opens both ports to the internal subnet only (`tasks/firewall.yml`).
- The role ends with a check that both ports answer (`tasks/verify.yml`). The health check runs the same one.

If you change `VNC_DISPLAY` or `WEBSOCKIFY_PORT`, set `AUTOBOT_VNC_SERVER_PORT` or `AUTOBOT_VNC_PORT` to match.
Otherwise the backend looks for the desktop on the old port.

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
- **The page loads but does not connect:** check that the VNC server listens on 5900 plus the display number.
- **Connection refused from another machine:** check that it is in the subnet the firewall rule allows.
