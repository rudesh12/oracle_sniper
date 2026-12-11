"""
OCI Always Free instance "sniper".

Keeps trying to launch a list of instances until Oracle has capacity, then
emails you the details. By default it asks for the whole Always Free compute
allowance:

    2 x VM.Standard.A1.Flex   (1 OCPU / 6 GB each, ARM)
    2 x VM.Standard.E2.1.Micro (1/8 OCPU / 1 GB each, AMD)

Designed to run from GitHub Actions on a cron, but works the same on any Linux box.

FREE-TIER GUARD: before every launch the script checks what the compartment
already uses and refuses any launch that would go over the Always Free limits
(A1 2 OCPU / 12 GB, 2 Micro VMs, 200 GB block storage). On a Pay As You Go
account a launch over those limits would succeed and be billed, so this matters.

SAFE FOR PUBLIC REPOS: GitHub Actions logs of a public repo are public, so this
script never prints OCIDs, IPs, emails or names of your resources. Everything
it logs goes through redact(), and the sensitive details are sent only by email.

All configuration comes from environment variables (see README.md).
"""

import os
import re
import smtplib
import sys
import time
from dataclasses import dataclass, field
from email.message import EmailMessage

import oci

IN_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"

A1_SHAPE = "VM.Standard.A1.Flex"
MICRO_SHAPE = "VM.Standard.E2.1.Micro"
GONE = ("TERMINATED", "TERMINATING")

# --------------------------------------------------------------------------- #
# Redaction - nothing identifying may reach the (public) log
# --------------------------------------------------------------------------- #

_REDACT_PATTERNS = [
    (re.compile(r"ocid1\.[A-Za-z0-9._-]+"), "ocid1.***"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "x.x.x.x"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "***@***"),
    (re.compile(r"\b[A-Za-z0-9]{4}:[A-Z]{2}-[A-Z]+-\d-(AD-\d)\b"), r"****:\1"),
    (re.compile(r"(?:[0-9a-f]{2}:){15}[0-9a-f]{2}", re.I), "**:**"),
    (re.compile(r"-----BEGIN[\s\S]*?-----END[^-]*-----"), "[private key]"),
    (re.compile(r"https?://\S+"), "[url]"),  # SDK errors embed OCIDs in URLs
]


def redact(text):
    text = str(text)
    for pattern, repl in _REDACT_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def mask(value):
    """Ask GitHub to mask a value we discovered at runtime (belt and braces)."""
    if IN_GITHUB and value:
        print(f"::add-mask::{value}", flush=True)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {redact(msg)}", flush=True)


def fail(msg):
    log(f"ERROR: {msg}")
    sys.exit(1)


def describe_error(err):
    """Short, safe description of an OCI ServiceError (its str() leaks OCIDs)."""
    return redact(f"HTTP {err.status} {err.code}: {err.message}")


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


def env(name, default=None, required=False):
    value = os.environ.get(name, "").strip()
    if not value:
        if required:
            fail(f"Missing required setting: {name}")
        return default
    return value


@dataclass
class Target:
    """One instance we want to exist."""
    name: str
    shape: str
    ocpus: float = 0.0
    mem: float = 0.0
    ads: list = field(default_factory=list)
    image_id: str = None

    @property
    def is_flex(self):
        return self.shape.endswith(".Flex")

    @property
    def size(self):
        if self.is_flex:
            return f"{self.ocpus:g} OCPU/{self.mem:g} GB"
        if self.shape == MICRO_SHAPE:
            return "1/8 OCPU/1 GB"
        return "fixed size"

    @property
    def label(self):
        return f"{self.name} ({self.size})"


DEFAULT_TARGETS = (
    f"free-arm-1={A1_SHAPE}:1:6,"
    f"free-arm-2={A1_SHAPE}:1:6,"
    f"free-micro-1={MICRO_SHAPE},"
    f"free-micro-2={MICRO_SHAPE}"
)


def parse_targets(raw):
    """'a=VM.Standard.A1.Flex:1:6,b=VM.Standard.E2.1.Micro' -> [Target, Target]"""
    usage = ("TARGETS must look like 'name=SHAPE:OCPUS:RAM_GB' for Flex shapes or "
             "'name=SHAPE' for fixed shapes, separated by commas")
    targets = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            fail(usage)
        name, spec = (s.strip() for s in part.split("=", 1))
        bits = spec.split(":")
        try:
            if bits[0].endswith(".Flex"):
                if len(bits) != 3:
                    fail(f"{usage} (Flex shape '{name}' needs OCPUS:RAM_GB)")
                targets.append(Target(name, bits[0], float(bits[1]), float(bits[2])))
            else:
                if len(bits) != 1:
                    fail(f"{usage} (fixed shape '{name}' takes no size)")
                targets.append(Target(name, bits[0]))
        except ValueError:
            fail(usage)
    if not targets:
        fail("TARGETS is empty")
    names = [t.name for t in targets]
    if len(set(names)) != len(names):
        fail("TARGETS has duplicate instance names")
    return targets


TENANCY = env("OCI_TENANCY_OCID", required=True)
OCI_CONFIG = {
    "user": env("OCI_USER_OCID", required=True),
    "tenancy": TENANCY,
    "fingerprint": env("OCI_FINGERPRINT", required=True),
    "key_content": env("OCI_PRIVATE_KEY", required=True),
    "region": env("OCI_REGION", "ap-mumbai-1"),
}
if env("OCI_KEY_PASSPHRASE"):
    OCI_CONFIG["pass_phrase"] = env("OCI_KEY_PASSPHRASE")

COMPARTMENT = env("OCI_COMPARTMENT_OCID", TENANCY)
SSH_PUBLIC_KEY = env("SSH_PUBLIC_KEY", required=True)
if "PRIVATE KEY" in SSH_PUBLIC_KEY or not SSH_PUBLIC_KEY.startswith(("ssh-", "ecdsa-")):
    fail("SSH_PUBLIC_KEY must be the contents of your .pub file (starts with 'ssh-rsa'). "
         "It looks like a private key was pasted - never use the private key here.")

SUBNET_OCID = env("OCI_SUBNET_OCID")                  # auto-detected if empty
AVAILABILITY_DOMAIN = env("OCI_AVAILABILITY_DOMAIN")  # auto-detected if empty
OS_NAME = env("OS_NAME", "Canonical Ubuntu")
OS_VERSION = env("OS_VERSION", "24.04")

TARGETS = parse_targets(env("TARGETS", DEFAULT_TARGETS))
# 50 GB is the default (OCI's minimum is 47-50 GB). 4 VMs x 50 GB = the whole
# 200 GB Always Free block storage.
BOOT_VOLUME_GB = int(env("BOOT_VOLUME_GB", "50"))
if BOOT_VOLUME_GB < 47:
    fail("BOOT_VOLUME_GB must be at least 47 (OCI minimum).")

# Free-tier guard: never launch something that would be billed.
FREE_TIER_GUARD = env("FREE_TIER_GUARD", "true").lower() not in ("false", "0", "no", "off")
FREE_A1_OCPUS = float(env("FREE_A1_OCPUS", "2"))
FREE_A1_MEMORY_GB = float(env("FREE_A1_MEMORY_GB", "12"))
FREE_MICRO_COUNT = int(env("FREE_MICRO_COUNT", "2"))
FREE_STORAGE_GB = float(env("FREE_STORAGE_GB", "200"))

RETRY_INTERVAL = int(env("RETRY_INTERVAL_SECONDS", "60"))
# Pause between two launch calls in one round. OCI rate-limits LaunchInstance hard
# (a second call 3 s after the first got HTTP 429), so keep this generous.
LAUNCH_GAP = int(env("LAUNCH_GAP_SECONDS", "20"))
RUN_MINUTES = float(env("RUN_MINUTES", "25"))  # how long one run keeps trying

SMTP_HOST = env("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(env("SMTP_PORT", "465"))
SMTP_USER = env("SMTP_USER")
SMTP_PASS = env("SMTP_PASS")
EMAIL_TO = env("EMAIL_TO", SMTP_USER)

NO_RETRY = oci.retry.NoneRetryStrategy()

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def set_github_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def send_email(subject, body):
    if not (SMTP_USER and SMTP_PASS and EMAIL_TO):
        log("Email not configured (SMTP_USER / SMTP_PASS / EMAIL_TO) - skipping email.")
        return
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = SMTP_USER
    msg["To"] = EMAIL_TO
    msg.set_content(body)
    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as s:
                s.login(SMTP_USER, SMTP_PASS)
                s.send_message(msg)
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as s:
                s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
                s.send_message(msg)
        log("Email sent.")
    except Exception as exc:  # never let email failure hide a created instance
        log(f"Email failed: {type(exc).__name__}: {exc}")


def is_capacity_error(err):
    return "capacity" in f"{err.code} {err.message}".lower()


def is_limit_error(err):
    return err.code == "LimitExceeded" or "limit" in (err.message or "").lower()


def live_instances(compute):
    instances = oci.pagination.list_call_get_all_results(
        compute.list_instances, compartment_id=COMPARTMENT
    ).data
    return [i for i in instances if i.lifecycle_state not in GONE]


def availability_domains(identity):
    if AVAILABILITY_DOMAIN:
        return [AVAILABILITY_DOMAIN]
    ads = [ad.name for ad in identity.list_availability_domains(compartment_id=TENANCY).data]
    if not ads:
        fail("No availability domains found - check region / credentials.")
    for ad in ads:
        mask(ad)
    return ads


def ads_offering(compute, ads, shape):
    """ADs where this shape exists (E2.1.Micro is often in only one AD)."""
    if AVAILABILITY_DOMAIN or len(ads) == 1:
        return list(ads)
    found = []
    for ad in ads:
        shapes = oci.pagination.list_call_get_all_results(
            compute.list_shapes, compartment_id=COMPARTMENT, availability_domain=ad
        ).data
        if any(s.shape == shape for s in shapes):
            found.append(ad)
    return found


def pick_subnet(network):
    if SUBNET_OCID:
        return SUBNET_OCID
    subnets = oci.pagination.list_call_get_all_results(
        network.list_subnets, compartment_id=COMPARTMENT, lifecycle_state="AVAILABLE"
    ).data
    public = [s for s in subnets if not s.prohibit_public_ip_on_vnic]
    # A public subnet is only reachable if its route table points at an internet gateway.
    usable = [s for s in public if has_internet_route(network, s.route_table_id)]
    if not usable:
        fail("No public subnet with an internet gateway found. In the OCI console: "
             "Networking > Virtual Cloud Networks > Start VCN Wizard > "
             "'Create VCN with Internet Connectivity'.")
    log(f"Internet-connected public subnet found ({len(usable)} available, using the first).")
    return usable[0].id


def has_internet_route(network, route_table_id):
    try:
        rules = network.get_route_table(route_table_id).data.route_rules or []
    except oci.exceptions.ServiceError:
        return False
    return any(r.network_entity_id and r.network_entity_id.startswith("ocid1.internetgateway")
               and r.destination == "0.0.0.0/0" for r in rules)


_image_cache = {}


def pick_image(compute, shape):
    """Latest OS image that runs on this shape (ARM for A1, x86 for Micro)."""
    override = env("OCI_IMAGE_OCID_MICRO" if shape == MICRO_SHAPE else "OCI_IMAGE_OCID")
    if override:
        return override
    if shape in _image_cache:
        return _image_cache[shape]
    images = compute.list_images(
        compartment_id=COMPARTMENT,
        operating_system=OS_NAME,
        operating_system_version=OS_VERSION,
        shape=shape,
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    preferred = [i for i in images if "minimal" not in i.display_name.lower()
                 and "gpu" not in i.display_name.lower()]
    chosen = (preferred or images or [None])[0]
    if chosen is None:
        fail(f"No image found for {OS_NAME} {OS_VERSION} on {shape}. "
             "Set OCI_IMAGE_OCID (A1) / OCI_IMAGE_OCID_MICRO (Micro).")
    log(f"Image for {shape}: {chosen.display_name}")  # public Oracle image name, not secret
    _image_cache[shape] = chosen.id
    return chosen.id


def public_ip_of(compute, network, instance_id):
    atts = compute.list_vnic_attachments(
        compartment_id=COMPARTMENT, instance_id=instance_id
    ).data
    for att in atts:
        if att.lifecycle_state == "ATTACHED":
            vnic = network.get_vnic(att.vnic_id).data
            if vnic.public_ip:
                return vnic.public_ip
    return None


def wait_until_running(compute, instance_id, timeout=600):
    end = time.time() + timeout
    state = None
    while time.time() < end:
        state = compute.get_instance(instance_id).data.lifecycle_state
        if state in ("RUNNING",) + GONE:
            return state
        time.sleep(10)
    return state


# --------------------------------------------------------------------------- #
# Free-tier guard
# --------------------------------------------------------------------------- #


class Usage:
    """What the compartment already uses, compared with the Always Free limits."""

    def __init__(self, a1_ocpus=0.0, a1_mem=0.0, micros=0, storage_gb=0.0):
        self.a1_ocpus = a1_ocpus
        self.a1_mem = a1_mem
        self.micros = micros
        self.storage_gb = storage_gb

    def __str__(self):
        return (f"A1 {self.a1_ocpus:g}/{FREE_A1_OCPUS:g} OCPU, {self.a1_mem:g}/{FREE_A1_MEMORY_GB:g} GB | "
                f"Micro {self.micros}/{FREE_MICRO_COUNT} | "
                f"storage {self.storage_gb:g}/{FREE_STORAGE_GB:g} GB")

    def refusal(self, t):
        """Why launching t would leave the Always Free tier, or None if it fits."""
        if self.storage_gb + BOOT_VOLUME_GB > FREE_STORAGE_GB:
            return (f"block storage would reach {self.storage_gb + BOOT_VOLUME_GB:g} GB "
                    f"(free: {FREE_STORAGE_GB:g} GB)")
        if t.shape == A1_SHAPE:
            if self.a1_ocpus + t.ocpus > FREE_A1_OCPUS or self.a1_mem + t.mem > FREE_A1_MEMORY_GB:
                return (f"A1 would reach {self.a1_ocpus + t.ocpus:g} OCPU / {self.a1_mem + t.mem:g} GB "
                        f"(free: {FREE_A1_OCPUS:g} / {FREE_A1_MEMORY_GB:g}); "
                        f"{self.a1_ocpus:g} OCPU / {self.a1_mem:g} GB already in use")
            return None
        if t.shape == MICRO_SHAPE:
            if self.micros + 1 > FREE_MICRO_COUNT:
                return f"already {self.micros} Micro VMs (free: {FREE_MICRO_COUNT})"
            return None
        return f"{t.shape} is not an Always Free shape"

    def add(self, t):
        self.storage_gb += BOOT_VOLUME_GB
        if t.shape == A1_SHAPE:
            self.a1_ocpus += t.ocpus
            self.a1_mem += t.mem
        elif t.shape == MICRO_SHAPE:
            self.micros += 1


def current_usage(compute, blockstorage, ads):
    usage = Usage()
    for inst in live_instances(compute):
        if inst.shape == A1_SHAPE and inst.shape_config:
            usage.a1_ocpus += inst.shape_config.ocpus or 0
            usage.a1_mem += inst.shape_config.memory_in_gbs or 0
        elif inst.shape == MICRO_SHAPE:
            usage.micros += 1
    # Boot volumes count even when kept after their instance was terminated.
    for ad in ads:
        boots = oci.pagination.list_call_get_all_results(
            blockstorage.list_boot_volumes, availability_domain=ad, compartment_id=COMPARTMENT
        ).data
        usage.storage_gb += sum(b.size_in_gbs or 0 for b in boots if b.lifecycle_state not in GONE)
    vols = oci.pagination.list_call_get_all_results(
        blockstorage.list_volumes, compartment_id=COMPARTMENT
    ).data
    usage.storage_gb += sum(v.size_in_gbs or 0 for v in vols if v.lifecycle_state not in GONE)
    return usage


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def launch(compute, t, ad, subnet_id):
    details = oci.core.models.LaunchInstanceDetails(
        compartment_id=COMPARTMENT,
        availability_domain=ad,
        display_name=t.name,
        shape=t.shape,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=t.ocpus, memory_in_gbs=t.mem
        ) if t.is_flex else None,
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            image_id=t.image_id, boot_volume_size_in_gbs=BOOT_VOLUME_GB
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id, assign_public_ip=True
        ),
        metadata={"ssh_authorized_keys": SSH_PUBLIC_KEY},
    )
    return compute.launch_instance(details, retry_strategy=NO_RETRY).data


def report_created(compute, network, t, inst, state):
    ip = public_ip_of(compute, network, inst.id)
    mask(ip)
    ip_text = ip or "(not assigned yet - check the console)"
    log(f"SUCCESS: {t.label} is {state}. Details sent by email (not logged).")
    send_email(
        f"OCI instance created: {t.name}",
        f"Your Oracle Cloud instance is ready.\n\n"
        f"Name:      {t.name}\n"
        f"Shape:     {t.shape} ({t.size} RAM)\n"
        f"Region:    {OCI_CONFIG['region']}\n"
        f"State:     {state}\n"
        f"Public IP: {ip_text}\n"
        f"OCID:      {inst.id}\n\n"
        f"Connect:   ssh -i <your-private-key> ubuntu@{ip_text}\n"
        f"(Oracle Linux images use the user 'opc' instead of 'ubuntu'.)\n",
    )


def finish(created, blocked):
    """All targets are either created or blocked: report and stop the workflow."""
    if blocked:
        lines = "\n".join(f"- {name}: {reason}" for name, reason in blocked.items())
        log(f"Stopping. {len(blocked)} instance(s) cannot be created for free:")
        for name, reason in blocked.items():
            log(f"  {name}: {reason}")
        send_email(
            "OCI sniper stopped",
            f"Created this time: {', '.join(created) or 'none'}\n\n"
            f"These instances were NOT created, because they would leave the Always Free tier "
            f"or OCI refused them with a limit error:\n{lines}\n\n"
            "Free up the quota (terminate the instance using it, and tick 'Permanently delete "
            "the attached boot volume'), then re-enable the workflow.",
        )
    else:
        log("All instances exist. Done.")
    set_github_output("done", "true")


def run():
    identity = oci.identity.IdentityClient(OCI_CONFIG)
    compute = oci.core.ComputeClient(OCI_CONFIG)
    network = oci.core.VirtualNetworkClient(OCI_CONFIG)
    blockstorage = oci.core.BlockstorageClient(OCI_CONFIG)

    existing = {i.display_name for i in live_instances(compute)}
    pending = []
    for t in TARGETS:
        if t.name in existing:
            log(f"{t.label}: already exists")
        else:
            pending.append(t)
    if not pending:
        finish([], {})
        return

    ads = availability_domains(identity)
    subnet_id = pick_subnet(network)
    blocked = {}
    for t in pending:
        t.ads = ads_offering(compute, ads, t.shape)
        if not t.ads:
            blocked[t.name] = f"{t.shape} is not offered in {OCI_CONFIG['region']}"
            continue
        t.image_id = pick_image(compute, t.shape)

    log(f"Region {OCI_CONFIG['region']} | wanted: {', '.join(t.label for t in pending)} | "
        f"boot volume {BOOT_VOLUME_GB} GB each | free-tier guard {'on' if FREE_TIER_GUARD else 'OFF'}")

    created = []
    deadline = time.time() + RUN_MINUTES * 60
    attempt = 0
    while True:
        attempt += 1
        wait = RETRY_INTERVAL
        usage = None
        if FREE_TIER_GUARD:
            usage = current_usage(compute, blockstorage, ads)
            if attempt == 1:
                log(f"In use now: {usage}")

        launched_one = False
        for t in list(pending):
            if t.name in blocked:
                continue
            if usage:
                reason = usage.refusal(t)
                if reason:
                    log(f"{t.label}: skipped - {reason}")
                    blocked[t.name] = reason
                    continue
            if launched_one:
                time.sleep(LAUNCH_GAP)  # stay under the LaunchInstance rate limit
            launched_one = True

            ad = t.ads[(attempt - 1) % len(t.ads)]
            try:
                inst = launch(compute, t, ad, subnet_id)
            except oci.exceptions.ServiceError as err:
                if is_capacity_error(err):
                    log(f"#{attempt} {t.label}: out of capacity")
                    continue
                if err.status == 429:
                    log(f"#{attempt} rate limited (429) - backing off")
                    wait = RETRY_INTERVAL * 3
                    break
                if is_limit_error(err):
                    log(f"#{attempt} {t.label}: service limit exceeded")
                    blocked[t.name] = f"OCI limit error: {describe_error(err)}"
                    continue
                raise

            mask(inst.id)
            log(f"Launch accepted for {t.label}! Waiting for RUNNING...")
            state = wait_until_running(compute, inst.id)
            if state in GONE:
                log(f"{t.label} went to {state} (capacity reclaimed). Will retry.")
                continue
            report_created(compute, network, t, inst, state)
            created.append(t.name)
            pending.remove(t)
            if usage:
                usage.add(t)

        if not [t for t in pending if t.name not in blocked]:
            finish(created, blocked)
            return
        if time.time() + wait > deadline:
            left = ", ".join(t.name for t in pending if t.name not in blocked)
            log(f"No capacity yet for: {left} ({attempt} attempt(s)). Next scheduled run will retry.")
            return
        time.sleep(wait)


def main():
    # Never let a raw traceback reach the log: OCI errors embed OCIDs and URLs.
    try:
        run()
    except oci.exceptions.ServiceError as err:
        hint = ""
        if err.status in (401, 404):
            hint = " (check OCI_USER_OCID / OCI_TENANCY_OCID / OCI_FINGERPRINT / OCI_PRIVATE_KEY and policies)"
        fail(describe_error(err) + hint)
    except oci.exceptions.InvalidConfig as err:
        fields = err.args[0] if err.args and isinstance(err.args[0], dict) else {}
        fail(f"Invalid OCI config, check these secrets: {', '.join(fields) or 'unknown'}")
    except Exception as err:
        fail(f"{type(err).__name__}: {err}")


if __name__ == "__main__":
    main()
