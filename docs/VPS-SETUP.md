# Installing VidClipper on a private VPS

This guide puts VidClipper on a rented Linux server (a VPS) where **only you
can reach it**. The server has no open ports on the internet. You reach it
over [Tailscale](https://tailscale.com), a free private network that only
your own signed-in devices (laptop, phone) can join.

```text
Your laptop / phone ── Tailscale (private, encrypted) ──► VPS
                                                         │ firewall: all incoming traffic blocked
                                                         ▼
                                    tailscale serve (HTTPS, private address)
                                                         │
                                           Caddy on 127.0.0.1:8080
                                             ├── /api, /media ──► API ── worker ── PostgreSQL
                                             └── everything else ──► frontend
```

What you end up with:

- VidClipper at an address like `https://vidclipper.tail1234.ts.net`,
  reachable only from your Tailscale devices.
- Scheduled posts that go out on time, because the server is always on.
- Nightly database backups.
- Updates with one command.

**Time:** about an hour. **Cost:** the VPS (roughly €8–15/month for the
recommended size); Tailscale's personal plan is free.

Every command below is meant to be copied as-is. Lines starting with `#` are
comments. Replace values written in `CAPITALS` with your own.

---

## Contents

1. [What you need](#1-what-you-need)
2. [Rent the server](#2-rent-the-server)
3. [First login and a user account](#3-first-login-and-a-user-account)
4. [Basic hardening](#4-basic-hardening)
5. [Tailscale](#5-tailscale)
6. [Close the firewall](#6-close-the-firewall)
7. [Install Docker](#7-install-docker)
8. [Get VidClipper](#8-get-vidclipper)
9. [Configure](#9-configure)
10. [Start it](#10-start-it)
11. [Open it privately](#11-open-it-privately)
12. [Check that YouTube works](#12-check-that-youtube-works)
13. [Connect your platforms](#13-connect-your-platforms-optional)
14. [Instagram: the one public piece](#14-instagram-the-one-public-piece-optional)
15. [Backups](#15-backups)
16. [Updating](#16-updating)
17. [Everyday commands](#17-everyday-commands)
18. [Prove it's private](#18-prove-its-private)
19. [Troubleshooting](#19-troubleshooting)
20. [Uninstalling](#20-uninstalling)

---

## 1. What you need

- A computer with a terminal (macOS, Linux, or Windows with PowerShell).
- An SSH key on that computer. Check with `ls ~/.ssh/id_ed25519.pub`. If it
  doesn't exist, create one with `ssh-keygen -t ed25519` (press Enter at
  every prompt).
- An account with a VPS provider. The examples use
  [Hetzner Cloud](https://www.hetzner.com/cloud); any provider offering
  Ubuntu 24.04 works the same way.
- A free [Tailscale account](https://login.tailscale.com/start). Sign in with
  Google, Microsoft, GitHub or Apple.
- Access to the VidClipper code repository. If it's private, you need a
  GitHub account with access to it.

## 2. Rent the server

Create a server with these settings:

| Setting | Value |
| --- | --- |
| Image | **Ubuntu 24.04** |
| Size, recommended | 4 vCPU, 8 GB RAM, 80 GB disk (Hetzner CAX21 ARM or CPX31) |
| Size, minimum | 2 vCPU, 4 GB RAM, 40 GB disk (vertical/captioned clips are 2–3× slower) |
| SSH key | Paste the contents of `~/.ssh/id_ed25519.pub` |
| Name | `vidclipper` |

Leave everything else at the defaults. Note the server's **public IPv4
address**; you only need it until Tailscale is set up.

> If the provider offers its own cloud firewall, you can leave it off. The
> server's own firewall (step 6) blocks everything anyway.

## 3. First login and a user account

From your computer:

```bash
ssh root@SERVER_IP
```

Answer `yes` to the fingerprint question. Then, on the server, create a
normal user called `vidclipper` that can use `sudo`, and give it your SSH
key:

```bash
adduser --gecos "" vidclipper          # choose a password; sudo asks for it
usermod -aG sudo vidclipper
rsync --archive --chown=vidclipper:vidclipper ~/.ssh /home/vidclipper
exit
```

Log back in as that user. From here on, everything runs as `vidclipper`:

```bash
ssh vidclipper@SERVER_IP
```

## 4. Basic hardening

Install updates, and turn on automatic security updates:

```bash
sudo apt update && sudo apt -y upgrade
sudo apt -y install unattended-upgrades jq curl git
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
```

Allow SSH logins with keys only, and never as root:

```bash
sudo tee /etc/ssh/sshd_config.d/99-vidclipper.conf >/dev/null <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sudo systemctl reload ssh
```

**Before closing this window**, open a second terminal and check that
`ssh vidclipper@SERVER_IP` still logs you in. If it doesn't, fix it from the
first window.

If the upgrade mentioned a new kernel, reboot now (`sudo reboot`), wait a
minute, and log back in.

## 5. Tailscale

### 5.1 Your own devices first

Install Tailscale on your computer and phone from
[tailscale.com/download](https://tailscale.com/download) and sign in to the
same account. These are the devices that will be able to open VidClipper.

### 5.2 Tailnet settings (once, in the browser)

Open the [admin console](https://login.tailscale.com/admin/dns), **DNS**
page:

1. **MagicDNS**: make sure it's enabled (it is by default).
2. **HTTPS Certificates**: click **Enable HTTPS**. This lets Tailscale give
   VidClipper a real HTTPS certificate for its private address.

### 5.3 The server

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --ssh --hostname vidclipper
```

The second command prints a login link. Open it, sign in, and approve the
server.

In the [Machines page](https://login.tailscale.com/admin/machines), open the
`vidclipper` machine's `…` menu and choose **Disable key expiry**. Otherwise
the server drops off your network after 180 days until you log it in again.

### 5.4 Switch SSH to Tailscale

From your computer, connect through Tailscale instead of the public IP:

```bash
ssh vidclipper@vidclipper
```

(`vidclipper` is the server's name on your private network.) If this works,
you no longer need the public IP. Do the rest of the guide in this
connection.

## 6. Close the firewall

Block every incoming connection except those arriving through Tailscale:

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow in on tailscale0
sudo ufw --force enable
sudo ufw status verbose
```

`ssh vidclipper@vidclipper` keeps working. `ssh vidclipper@SERVER_IP` now
times out, and so does everything else on the public address.

> Docker is known to bypass ufw for container ports it publishes. That doesn't
> matter here: VidClipper publishes ports only on `127.0.0.1` (loopback),
> which the outside world can't reach at all.

## 7. Install Docker

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker vidclipper
exit
```

Log back in (`ssh vidclipper@vidclipper`) so the group change applies, then
check:

```bash
docker run --rm hello-world
docker compose version          # must be v2.24.4 or newer
```

## 8. Get VidClipper

Clone the repository into your home folder:

```bash
cd ~
git clone https://github.com/OWNER/VidClipper.git vidclipper
cd vidclipper
```

If the repository is private, the quickest way is the GitHub CLI:

```bash
sudo apt -y install gh
gh auth login            # GitHub.com → HTTPS → Login with a web browser
git clone https://github.com/OWNER/VidClipper.git vidclipper
```

## 9. Configure

Create the settings file from the template and lock it down (it will hold
passwords and tokens):

```bash
cp deploy/env.example .env
chmod 600 .env
```

Find your server's private address:

```bash
tailscale status --json | jq -r .Self.DNSName | sed 's/\.$//'
# e.g. vidclipper.tail1234.ts.net
```

Generate a database password:

```bash
openssl rand -hex 24
```

Edit `.env` (`nano .env`; save with Ctrl+O, Enter, quit with Ctrl+X) and set
the two required values:

```bash
PUBLIC_URL=https://vidclipper.tail1234.ts.net     # https:// + the address above
POSTGRES_PASSWORD=paste-the-generated-password
```

Leave the rest for now. Every setting is explained inside the file.

> The database password is set when the database is first created. Pick it
> now and don't change it later, unless you also change it inside PostgreSQL.

## 10. Start it

```bash
deploy/deploy.sh --no-pull
```

The first run builds everything, including the caption model (about
0.5 GB), and takes roughly 10 minutes. It ends with
`VidClipper is up. Open https://…`. Containers restart automatically after a
crash or a reboot.

## 11. Open it privately

Publish the app on your private network:

```bash
sudo tailscale serve --bg http://127.0.0.1:8080
tailscale serve status
```

On your computer or phone (with Tailscale on), open your `PUBLIC_URL`. The
first visit can take a few seconds while Tailscale issues the HTTPS
certificate. Paste a video link and make a clip to check everything works.

This setting survives reboots. Devices that aren't on your tailnet can't
open the address at all.

## 12. Check that YouTube works

YouTube often bot-checks servers in data centers ("Sign in to confirm you're
not a bot"). Twitch and Kick are usually fine. Run the check:

```bash
deploy/check-youtube.sh
```

If it ends with `YouTube works from this server.`, you're done with this
step. If it says YouTube is bot-checking the server, pick one fix:

### Option A: your YouTube cookies (free)

This makes yt-dlp look like your logged-in browser. A secondary Google
account is safer than your main one.

1. On your computer, open YouTube in a browser and sign in.
2. Export cookies for `youtube.com` in Netscape format, for example with the
   "Get cookies.txt LOCALLY" browser extension. Save the file as
   `youtube-cookies.txt`.
3. Copy it to the server from your computer:

   ```bash
   scp youtube-cookies.txt vidclipper@vidclipper:~/vidclipper/config/
   ```

4. On the server, make it writable (yt-dlp saves refreshed cookies back to
   it) and point VidClipper at it:

   ```bash
   chmod 666 ~/vidclipper/config/youtube-cookies.txt
   # in .env:
   YTDLP_EXTRA_ARGS=--cookies /config/youtube-cookies.txt
   ```

5. Apply and re-check:

   ```bash
   deploy/deploy.sh --no-pull && deploy/check-youtube.sh
   ```

Cookies eventually expire. If YouTube clips start failing weeks later,
export fresh ones.

### Option B: a residential proxy (paid)

Send yt-dlp's traffic through a proxy service with residential IPs:

```bash
# in .env:
YTDLP_EXTRA_ARGS=--proxy http://USER:PASSWORD@PROXY_HOST:PORT
```

Then `deploy/deploy.sh --no-pull && deploy/check-youtube.sh`.

## 13. Connect your platforms (optional)

To publish to YouTube Shorts, TikTok, X or Instagram Reels, each platform
needs a developer app that you create once. The redirect (callback) URL to
register is:

```text
https://YOUR-PUBLIC_URL-HOST/api/connect/PLATFORM/callback
```

with `PLATFORM` one of `youtube`, `tiktok`, `x`, `instagram`. Example:
`https://vidclipper.tail1234.ts.net/api/connect/youtube/callback`.

1. Open VidClipper → **Accounts** → **Connect** on a platform. The page
   shows that platform's setup steps and its exact callback URL to copy.
   More detail per platform: [PUBLISHING-SETUP.md](PUBLISHING-SETUP.md).
2. Put the app's two values in `.env` (for example `GOOGLE_CLIENT_ID` and
   `GOOGLE_CLIENT_SECRET`).
3. Apply: `deploy/deploy.sh --no-pull`.
4. Back on **Accounts**, click **Connect** and approve.

**Why this works on a private address:** the platform sends *your browser*
back to the callback URL; the platform's servers never contact VidClipper.
Your browser is on Tailscale, so the private address is enough. The address
is real HTTPS, which Google, TikTok, Meta and X require.

## 14. Instagram: the one public piece (optional)

Skip this section if you don't publish to Instagram.

Instagram doesn't accept uploads from this kind of app: Meta's servers
download the video themselves, from a public HTTPS URL. VidClipper therefore
has a second, separate entrance (`127.0.0.1:8081`) that serves **only clip
files**: `GET /media/clips/<id>.mp4`, nothing else (no pages, no API, no
thumbnails). Each clip id is a random 128-bit UUID, so a clip can only be
fetched by someone who has its exact link.

Publish that entrance to the internet with Tailscale Funnel:

```bash
sudo tailscale funnel --bg --https=8443 http://127.0.0.1:8081
```

If Funnel isn't enabled for your tailnet yet, the command prints a link to
enable it. Open it, approve, and run the command again.

Then tell VidClipper to give Instagram that address:

```bash
# in .env (same host as PUBLIC_URL, with :8443):
MEDIA_PUBLIC_URL=https://vidclipper.tail1234.ts.net:8443
```

Apply with `deploy/deploy.sh --no-pull`.

The app itself stays private: `https://…ts.net` (port 443) is served only to
your tailnet, and only port 8443's clip files are public. To turn the public
part off again:

```bash
sudo tailscale funnel --https=8443 off
```

## 15. Backups

`deploy/backup.sh` saves the database to `backups/` and keeps the newest 14
dumps. The database holds your clip list, schedules and platform
connections. Clip files aren't included, since you can re-make clips.

Run it every night at 03:30 with cron:

```bash
crontab -e
# add this line at the end, save and quit:
30 3 * * * cd /home/vidclipper/vidclipper && deploy/backup.sh >> /home/vidclipper/vidclipper/backups/backup.log 2>&1
```

Test it once by hand: `deploy/backup.sh`.

**Keep a copy off the server.** A backup on the same disk doesn't survive
losing the server. The simplest option is to pull the backups to your own
computer now and then:

```bash
rsync -av vidclipper@vidclipper:vidclipper/backups/ ~/vidclipper-backups/
```

Also keep a copy of `.env` somewhere safe (a password manager is ideal). It
has your database password and platform secrets.

To restore a backup (this replaces the current database):

```bash
deploy/restore.sh backups/vidclipper-YYYYMMDD-HHMMSS.sql.gz
```

## 16. Updating

```bash
cd ~/vidclipper
deploy/backup.sh       # a fresh backup first
deploy/deploy.sh       # pulls the latest code, rebuilds, restarts
```

Database changes are applied automatically when the API starts. Clips in
progress during the restart are picked up again automatically.

## 17. Everyday commands

Run these in `~/vidclipper`. A shortcut saves typing:

```bash
echo "alias vc='docker compose -f docker-compose.yml -f docker-compose.prod.yml'" >> ~/.bashrc
source ~/.bashrc
```

| What | Command |
| --- | --- |
| Status of all containers | `vc ps` |
| Follow the worker's log (clip and publish jobs) | `vc logs -f worker` |
| Follow everything | `vc logs -f` |
| Restart after editing `.env` | `deploy/deploy.sh --no-pull` |
| Stop everything | `vc down` |
| Start again | `vc up -d` |
| Disk usage of Docker | `docker system df` |
| Free disk space from old images | `docker image prune -f` |

Clips are deleted after `CLIP_RETENTION_DAYS` (30 by default in
`env.example`); set it to `0` to keep them forever.

## 18. Prove it's private

From a device that is **not** on Tailscale (for example your phone with
Tailscale switched off, on mobile data):

- Your `PUBLIC_URL` doesn't load.
- `http://SERVER_IP:8080`, `http://SERVER_IP:8000` and `ssh SERVER_IP` time
  out.

On the server, list everything that listens for connections:

```bash
sudo ss -tlnp
```

Only these should appear: `127.0.0.1:8080` and `127.0.0.1:8081` (Caddy,
loopback only), `127.0.0.53:53` (the system's DNS), SSH on `0.0.0.0:22` /
`[::]:22` (blocked by the firewall), and Tailscale's addresses
(`100.x.y.z`). Nothing from VidClipper listens on a public address.

If you set up the Instagram entrance (step 14), the only public thing is
`https://YOUR-HOST:8443/media/clips/<id>.mp4` for clips whose id someone
knows.

## 19. Troubleshooting

| Symptom | What to do |
| --- | --- |
| `deploy.sh` says `set POSTGRES_PASSWORD in .env` | A required value is empty in `.env` (step 9). |
| `deploy.sh` times out waiting for the app | Read the logs it prints. `vc logs api` usually shows the cause (a wrong `POSTGRES_PASSWORD` after the first start, for example). |
| The address doesn't load on your laptop | Check Tailscale is on (`tailscale status` on the laptop lists `vidclipper`). On the server, check `tailscale serve status` and `vc ps`. |
| Browser warns about the certificate | Wait a minute on the first visit. Check **HTTPS Certificates** is enabled (step 5.2). |
| YouTube clips fail with "Video unavailable" or bot messages | Run `deploy/check-youtube.sh` and follow step 12. |
| "Connect" returns with an error | The callback URL registered in the platform's app must match the one on the Accounts page exactly, and the app's id and secret must be in `.env` (then `deploy/deploy.sh --no-pull`). |
| Instagram posts fail | Check `MEDIA_PUBLIC_URL` and `tailscale funnel status`. From a phone off Tailscale, the clip URL shown in VidClipper (with `:8443`) must download. |
| Scheduled post went out late | The server was down or restarting at that time; posts go out as soon as it's back. |
| Disk is filling up | Lower `CLIP_RETENTION_DAYS`, then `docker image prune -f`. |
| The server disappeared from Tailscale | Its key expired; log it in again with `sudo tailscale up`, and disable key expiry (step 5.3). |

## 20. Uninstalling

```bash
cd ~/vidclipper
sudo tailscale serve reset           # stop publishing on your tailnet
sudo tailscale funnel --https=8443 off
vc down -v                           # removes containers, the database and all clips
```

Then delete the server in your provider's console, and remove the machine
from the [Tailscale admin console](https://login.tailscale.com/admin/machines).
