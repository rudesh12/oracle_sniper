# OCI Always Free Instance Sniper

Oracle Cloud's **Always Free instances** (ARM `VM.Standard.A1.Flex`, 2 OCPU / 12 GB RAM in total,
and two AMD `VM.Standard.E2.1.Micro`) are often unavailable in popular regions such as Mumbai, Hyderabad, Frankfurt or Ashburn,
failing with **"Out of host capacity"**.

This project runs on **GitHub Actions** every 15 minutes, retries the launch about once a
minute, and as soon as Oracle has capacity it creates the instances and **emails you** the
details. When everything it can get for free exists, the workflow **disables itself**.

- Free: GitHub Actions minutes are unlimited for public repositories
- No PC or server has to stay on
- Safe in a public repo: no OCIDs, IPs, emails or keys are ever printed to the logs

---

## How it works

1. Reads the list of wanted instances (`TARGETS`). By default the whole Always Free compute allowance:
   `free-arm-1` and `free-arm-2` (A1, 1 OCPU / 6 GB each), `free-micro-1` and `free-micro-2`
   (E2.1.Micro, 1/8 OCPU / 1 GB each), each with a 50 GB boot volume (4 × 50 = the free 200 GB).
2. Skips any target whose name already exists.
3. **Free-tier guard:** counts what the compartment already uses (A1 OCPUs and memory, Micro VMs,
   boot and block volume GB) and skips any target that would go over the Always Free limits.
   Example: if you already have one A1 instance with 2 OCPU / 12 GB, the two A1 targets are
   skipped and only the Micro VMs are tried.
4. Auto-detects the availability domain, a public subnet and the latest Ubuntu 24.04 image for
   each shape (ARM for A1, x86 for Micro).
5. On "out of capacity" it waits 60 s and retries, with 20 s between launch calls;
   on `429 TooManyRequests` it backs off 3x longer.
6. Every instance that reaches `RUNNING` is emailed to you (public IP and OCID, **by email only**).
   When every target is created or skipped, it emails a summary and disables the workflow.

---

## Setup

### 1. Get your own copy
**Fork** this repository (or copy the files into a new repository). On a fork, open the
**Actions** tab and click *"I understand my workflows, go ahead and enable them"*.

> Keep the repository **public** so Actions minutes stay free. Secrets remain encrypted and
> hidden in public repositories. For private repositories see [Private repositories](#private-repositories).

### 2. Create an OCI API key
1. OCI Console → profile icon (top right) → **My profile** → **API keys** → **Add API key**
2. Select **Generate API key pair**, click **Download private key** (`.pem`), then **Add**
3. From the *Configuration file preview*, note `user`, `fingerprint`, `tenancy` and `region`

### 3. Create a network
OCI Console → **Networking → Virtual Cloud Networks → Start VCN Wizard →
Create VCN with Internet Connectivity**. The script finds the public subnet automatically.

### 4. Create an SSH key (works on Windows PowerShell, Linux and macOS)
```bash
ssh-keygen -t rsa -b 4096 -f oci_ssh
```
- Contents of `oci_ssh.pub` → secret `SSH_PUBLIC_KEY`
- Keep `oci_ssh` (the private key) safe on your machine; you log in with it. **Never commit it.**

### 5. Create an email app password (Gmail example)
1. Turn on **2-Step Verification** for the Google account
2. Create an app password at <https://myaccount.google.com/apppasswords>

> Consider a separate email account just for these notifications. Any SMTP provider works;
> set `SMTP_HOST` / `SMTP_PORT` accordingly (port 465 = SSL, anything else = STARTTLS).

### 6. Add the GitHub secrets
Repository → **Settings → Secrets and variables → Actions → New repository secret**

| Secret | Value | Required |
|---|---|---|
| `OCI_USER_OCID` | `user` from the configuration preview | Yes |
| `OCI_TENANCY_OCID` | `tenancy` from the configuration preview | Yes |
| `OCI_FINGERPRINT` | `fingerprint` from the configuration preview | Yes |
| `OCI_PRIVATE_KEY` | full contents of the downloaded `.pem`, including the BEGIN/END lines | Yes |
| `SSH_PUBLIC_KEY` | contents of `oci_ssh.pub` | Yes |
| `SMTP_USER` | sender email address | For email |
| `SMTP_PASS` | app password | For email |
| `EMAIL_TO` | recipient (defaults to `SMTP_USER`) | No |
| `OCI_KEY_PASSPHRASE` | only if your API key has a passphrase | No |
| `OCI_COMPARTMENT_OCID` | defaults to the root compartment (tenancy) | No |
| `OCI_SUBNET_OCID`, `OCI_IMAGE_OCID` (A1), `OCI_IMAGE_OCID_MICRO`, `OCI_AVAILABILITY_DOMAIN` | empty = auto-detect | No |

Optional **Variables** (same page, *Variables* tab). These are not secret and are visible in logs:

| Variable | Default | Meaning |
|---|---|---|
| `OCI_REGION` | `ap-mumbai-1` | your home region, e.g. `ap-hyderabad-1`, `eu-frankfurt-1` |
| `TARGETS` | 2 × A1 1/6 + 2 × Micro | comma list of `name=SHAPE:OCPUS:RAM_GB` (Flex) or `name=SHAPE` (fixed), e.g. `web=VM.Standard.A1.Flex:2:12,tiny=VM.Standard.E2.1.Micro` |
| `BOOT_VOLUME_GB` | `50` | boot disk size per instance (Always Free total is 200 GB) |
| `FREE_TIER_GUARD` | `true` | `false` lets it launch beyond the Always Free limits (**may be billed**) |
| `LAUNCH_GAP_SECONDS` | `20` | pause between two launch calls (OCI rate-limits launches) |
| `RUN_MINUTES` | `25` | how long one run keeps retrying (keep below the workflow `timeout-minutes: 35`) |
| `RETRY_INTERVAL_SECONDS` | `60` | delay between attempts (don't go lower) |

### 7. Run it
**Actions → OCI Free Tier Sniper → Run workflow.** The log looks like this:
```
[10:01:12] Image for VM.Standard.A1.Flex: Canonical-Ubuntu-24.04-aarch64-...
[10:01:13] Image for VM.Standard.E2.1.Micro: Canonical-Ubuntu-24.04-...
[10:01:13] Region ap-mumbai-1 | wanted: free-arm-1 (1 OCPU/6 GB), ... | boot volume 50 GB each | free-tier guard on
[10:01:14] In use now: A1 0/2 OCPU, 0/12 GB | Micro 0/2 | storage 0/200 GB
[10:01:15] #1 free-arm-1 (1 OCPU/6 GB): out of capacity
```
After that the schedule keeps it running. When you get the email, connect with:
```bash
ssh -i oci_ssh ubuntu@<PUBLIC_IP>
```
(Oracle Linux images use the user `opc` instead of `ubuntu`.)

---

## Security

- **Never commit keys.** `.gitignore` already blocks `.pem`, `oci_ssh*`, `.oci/` and `.env`.
  Check `git status` before every commit.
- **Actions logs of public repositories are public.** Every account-specific value is therefore
  a *secret* (secrets are masked in logs; variables are not), and the script strips OCIDs, IPs,
  emails, fingerprints, URLs and keys from every line it prints. Instance details go only to email.
- **Forks never receive your secrets.** The workflow has no `pull_request` trigger, and scheduled
  workflows are disabled on forks by default.
- **If something leaks:** delete the API key in the OCI Console and create a new one, revoke the
  email app password, and update the GitHub secrets. Removing it from git history is not enough;
  the credential itself must be revoked.
- **Hide your personal email in commits:** GitHub → Settings → Emails → *Keep my email addresses
  private*, then use your `@users.noreply.github.com` address in `git config user.email`.

---

## Tips

- **Upgrading to Pay As You Go** is widely reported to make A1 capacity much easier to get. You are
  not charged while you stay within the Always Free limits (A1: 2 OCPU / 12 GB total since mid-2026; 200 GB block
  storage), but set up a **budget alert** (Billing → Budgets) just in case.
- Want one big A1 instance instead of two? Set `TARGETS` to
  `free-arm-server=VM.Standard.A1.Flex:2:12,free-micro-1=VM.Standard.E2.1.Micro,free-micro-2=VM.Standard.E2.1.Micro`.
- The OCI console may still show an older "4 OCPUs and 24 GB" A1 banner; Oracle's Always Free
  page says 2 OCPU / 12 GB. If your tenancy really gets more, raise `FREE_A1_OCPUS` / `FREE_A1_MEMORY_GB`.
- GitHub disables scheduled workflows after 60 days without repository activity. Re-enable it from
  the Actions tab if needed.
- To run again later: **Actions → OCI Free Tier Sniper → Enable workflow**.

### Private repositories
Private repositories get 2,000 free Actions minutes per month. Set the variable `RUN_MINUTES=1`
and change the cron in `.github/workflows/oci-sniper.yml` to `*/30 * * * *`, otherwise the
minutes run out quickly.

## Using the OCI CLI from your PC
Forgot your OCIDs? Let the repo email them to you as a ready-made CLI config:

1. **Actions → Email me my OCI CLI config → Run workflow.** You get an email with an attachment
   named `config` that holds only your user OCID, tenancy OCID, key fingerprint and region
   (never the private key). The format is shown in [`oci_config.example`](oci_config.example).
2. Save it as `~/.oci/config` (Windows: `C:\Users\<you>\.oci\config`, no extension).
3. Copy the API private key `.pem` you downloaded when creating the API key to `~/.oci/oci_api_key.pem`.
4. `pip install oci-cli`, then for example list your instances:
   `oci compute instance list --compartment-id <tenancy-ocid> --output table`

## Running locally or on a Linux server
```bash
pip install -r requirements.txt
export OCI_USER_OCID=... OCI_TENANCY_OCID=... OCI_FINGERPRINT=...
export OCI_PRIVATE_KEY="$(cat ~/.oci/oci_api_key.pem)"
export SSH_PUBLIC_KEY="$(cat oci_ssh.pub)"
# A large RUN_MINUTES makes the script loop until it gets an instance
RUN_MINUTES=100000 python oracle_sniper.py
```
---

## About the Creator

Built and maintained by **[GhostDevExplains](https://www.youtube.com/@ghostdevexplains)**.

Subscribe for more tutorials on cloud computing, AI development tools, automation, and developer resources.

**YouTube:** https://www.youtube.com/@ghostdevexplains
**Website:** https://www.ghostdevexplains.com
---

## Disclaimer
This project only uses Oracle's official API. You are responsible for complying with the Oracle
Cloud and GitHub terms of service for your own accounts.
