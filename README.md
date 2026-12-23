# Homelab deployment controller

This restores manifest-based deployment on a dedicated Linux hosting VM. The old reusable GitHub Actions SSH workflow is retained for legacy callers; new projects should use the server-side controller instead.

## New project

Use the `webapp-template` repository, or add `whodrey.site.yml` to an existing trusted application with a Compose file:

```yaml
enabled: true
name: my-app
hostname: my-app.whodrey.com
type: docker
service: frontend
container_port: 80
health_path: /
access: private
# host_port: 18005
# compose_file: compose.yml
```

- Push to the default `main` branch of an opted-in repository; the timer polls each minute.
- `private`: binds only to loopback on the hosting VM (no DNS or tunnel route). Use SSH forwarding for private development.
- `public`: creates a proxied CNAME and hostname ingress on the hosting tunnel, after the application passes its health check.
- `protected`: requires a configured Access email allow-list and Access API permission; creates/verifies policy before exposing the hostname.
- Host ports are allocated from 18000–29999; specify one in that range if needed. All other service ports stay internal. The hostname, port and access cannot be changed in-place without manual migration to avoid accidentally changing existing exposure.
- Each push is identified by commit SHA. The previous successful deployment remains available for rollback if the next health check fails. Repositories with missing manifests, disabled manifests, non-main default branches, archived repos, forks and templates are ignored. Disabling a manifest stops updates, it does **not** delete an existing application or route.

This controller is intended for trusted source code in your own organization, not untrusted contributors. Compose supports common app services, repository-relative Dockerfiles, declared local named volumes and read-only project bind mounts. Host networking, privileged containers, host mounts, external networks/volumes and unsupported options are rejected. App-specific secrets should be provisioned separately; never commit secrets.

## Install and configure (Ubuntu, as administrator)

Install Docker Engine, Compose v2, git, python3-yaml, and the official cloudflared package. Then:

```sh
cd server
python3 -m unittest -v
sudo bash install.sh
sudo python3 /opt/whodrey-deploy/configure.py
sudo python3 /opt/whodrey-deploy/deploy.py tunnel
sudo systemctl enable --now whodrey-tunnel.service
sudo systemctl enable --now whodrey-deploy.timer
sudo systemctl start whodrey-deploy.service
```

For private-only deployment, omit the tunnel setup and tunnel service. Configure a fine-grained GitHub token for the chosen organization, Contents read-only and Metadata read-only. Choose all repositories if new repositories should be discovered automatically. Cloudflare token: selected account Tunnel Write; selected zone DNS Write and Zone Read. Protected mode also requires Access Apps and Policies Write on the selected account, and an explicit email allow-list. Credentials are entered interactively, kept root-only on the VM, never put into project repositories or logs.

```sh
sudo python3 /opt/whodrey-deploy/deploy.py status
sudo journalctl -u whodrey-deploy.service -n 100 --no-pager
sudo journalctl -u whodrey-tunnel.service -n 50 --no-pager
sudo docker compose ls
```

