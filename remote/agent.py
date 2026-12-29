#!/usr/bin/env python3
"""m-vi agent. Lives in ~/.mvi on each PC, stdlib only.

cron runs `agent.py tick` every minute: it starts the next queued step when the PC
is free and pauses the running one before a blocked period begins. The desktop app
talks to it over SSH with the other commands, so the app does not need to stay open.
"""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

HOME = os.environ.get("MVI_HOME") or os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HOME, "state.json")
CONFIG = os.path.join(HOME, "config.json")
JOBS = os.path.join(HOME, "jobs")
CRON_MARK = "# m-vi-agent"
ACTIVE = ("running", "pausing", "stopping")
FINISHED = ("done", "failed", "cancelled", "skipped")
PAUSED_EXIT = 75
GPU_BUSY_EXIT = 76  # training ran out of GPU memory, most likely because another program holds it
GPU_BUSY_RETRIES = 6
GPU_BUSY_WAIT = 600
MAX_CRASHES = 5

DEFAULT_CONFIG = {
    "schedule": {"tz": "Asia/Ho_Chi_Minh", "lead_minutes": 10, "blocked": ["0" * 48] * 7},
    "profile": {},
}


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return json.loads(json.dumps(default))


def write_json(path, value):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(value, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@contextmanager
def locked_state():
    os.makedirs(JOBS, exist_ok=True)
    with open(os.path.join(HOME, "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_json(STATE, {"queue": []})
        yield state
        write_json(STATE, state)


def steps():
    return read_json(os.path.join(HOME, "steps.json"), {"steps": []})["steps"]


def zone(name):
    from zoneinfo import ZoneInfo
    return ZoneInfo(name)


HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


def weekly_windows(config, now):
    """Concrete windows of the repeating pauses, from yesterday to 8 days ahead, in the PC's
    time zone. An end at or before the start means the next day (22:00-07:00 runs overnight)."""
    tz = zone(config["schedule"]["tz"])
    today = datetime.fromtimestamp(now, tz).date()
    skip = {k["id"] for k in config.get("skip", [])}
    out = []
    for w in config.get("weekly", []):
        if not w.get("on", True):
            continue
        sh, sm = map(int, w["start"].split(":"))
        eh, em = map(int, w["end"].split(":"))
        for k in range(-1, 9):
            day = today + timedelta(days=k)
            if day.weekday() not in w["days"]:
                continue
            start = datetime(day.year, day.month, day.day, sh, sm, tzinfo=tz)
            end_day = day + timedelta(days=1) if (eh, em) <= (sh, sm) else day
            end = datetime(end_day.year, end_day.month, end_day.day, eh, em, tzinfo=tz)
            oid = f"{w['id']}:{day.isoformat()}"
            if end.timestamp() > now and oid not in skip:
                out.append({"id": oid, "weekly": w["id"], "start": int(start.timestamp()), "end": int(end.timestamp())})
    return out


def with_pauses(config, now):
    """The weekly schedule plus the one-off and repeating pauses that are not over yet."""
    once = [p for p in config.get("pauses", []) if p["end"] > now]
    return dict(config["schedule"], pauses=sorted(once + weekly_windows(config, now), key=lambda p: p["start"]))


def in_pause(schedule, epoch):
    return next((p for p in schedule.get("pauses", []) if p["start"] <= epoch < p["end"]), None)


def blocked_at(schedule, epoch):
    if in_pause(schedule, epoch):
        return True
    t = datetime.fromtimestamp(epoch, zone(schedule["tz"]))
    return schedule["blocked"][t.weekday()][t.hour * 2 + t.minute // 30] == "1"


def pause_near(schedule, now):
    """The one-off pause that is on now or starts within lead_minutes, or None."""
    lead = schedule["lead_minutes"] * 60
    return next((p for p in schedule.get("pauses", []) if p["start"] - lead <= now < p["end"]), None)


def must_be_free(schedule, now):
    """True if `now` or any moment in the next lead_minutes is blocked."""
    if pause_near(schedule, now):
        return True
    end = now + schedule["lead_minutes"] * 60
    t = now
    while t < end:
        if blocked_at(schedule, t):
            return True
        t += 60
    return blocked_at(schedule, end)


def next_change(schedule, now):
    """Epoch of the next blocked<->free boundary, or None if it never changes."""
    cur = blocked_at(schedule, now)
    first = (int(now) // 1800 + 1) * 1800
    times = {first + k * 1800 for k in range(48 * 8)}
    times |= {t for p in schedule.get("pauses", []) for t in (p["start"], p["end"]) if t > now}
    return next((t for t in sorted(times) if blocked_at(schedule, t) != cur), None)


def boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except FileNotFoundError:
        return "unknown"


def job_pids(job_id):
    """Every live process that belongs to a job, found by the env var it inherited.
    Catches torchrun workers even if they leave the parent's process group."""
    needle = ("MVI_JOB=" + job_id).encode()
    found = []
    for name in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as f:
                if needle in f.read().split(b"\0"):
                    found.append(int(name))
        except OSError:
            pass
    return found


def kill_job(job_id, sig=signal.SIGKILL):
    for pid in job_pids(job_id):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def job_dir(job_id):
    return os.path.join(JOBS, job_id)


def note(job_id, text):
    with open(os.path.join(job_dir(job_id), "log.txt"), "a") as f:
        f.write(f"[agent {time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")


def start(item, config):
    d = job_dir(item["id"])
    os.makedirs(d, exist_ok=True)
    for stale in ("exit", "pause"):
        if os.path.exists(os.path.join(d, stale)):
            os.remove(os.path.join(d, stale))
    write_json(os.path.join(d, "profile.json"), config.get("profile", {}))
    env = dict(os.environ)
    env.update(MVI_HOME=HOME, MVI_JOB=item["id"], MVI_JOB_DIR=d, MVI_STEP=item["step"],
               MVI_PAUSE_FILE=os.path.join(d, "pause"), PYTHONUNBUFFERED="1")
    note(item["id"], "starting " + item["step"])
    script = 'bash "$MVI_HOME/steps/run.sh"; rc=$?; echo $rc > "$MVI_JOB_DIR/exit.tmp"; mv "$MVI_JOB_DIR/exit.tmp" "$MVI_JOB_DIR/exit"'
    with open(os.path.join(d, "log.txt"), "a") as log:
        subprocess.Popen(["bash", "-c", script], env=env, cwd=HOME, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    item.update(state="running", boot=boot_id(), started=time.time(), message="")


def settle(state, now):
    """Move active items forward based on what their processes did."""
    for item in state["queue"]:
        if item["state"] not in ACTIVE:
            continue
        jid = item["id"]
        exit_file = os.path.join(job_dir(jid), "exit")
        code = None
        if os.path.exists(exit_file):
            with open(exit_file) as f:
                code = int(f.read().strip() or 1)
        alive = code is None and item.get("boot") == boot_id() and (
            job_pids(jid) or now - item.get("started", 0) < 15)

        if alive:
            if item["state"] in ("pausing", "stopping") and now >= item.get("kill_at", 0):
                note(jid, "did not exit in time, killing it")
                kill_job(jid)
            continue

        kill_job(jid)  # stray workers
        if item["state"] == "stopping":
            item.update(state="cancelled", message="stopped by you", ended=now)
        elif code == 0:
            item.update(state="done", message="", ended=now)
            if resumable(item):
                # A second entry for the same step would find no checkpoint and train again from
                # step 0, then overwrite this result.
                for other in state["queue"]:
                    if other["step"] == item["step"] and other["state"] in ("queued", "paused"):
                        other.update(state="skipped", message="already finished by another queue entry", ended=now)
        elif item["state"] == "pausing" or code == PAUSED_EXIT:
            item.update(state="paused", message="paused by you" if item.get("held") else "paused for blocked hours")
        elif code == GPU_BUSY_EXIT:
            if now - item.get("started", now) > 1800:
                item["gpu_busy"] = 0  # it trained for a while, so count afresh
            item["gpu_busy"] = item.get("gpu_busy", 0) + 1
            if item["gpu_busy"] > GPU_BUSY_RETRIES:
                item.update(state="failed", ended=now,
                            message=f"out of GPU memory {GPU_BUSY_RETRIES + 1} times. Stop the other GPU programs, then add the step again (it resumes from its checkpoint)")
            else:
                retry = now + GPU_BUSY_WAIT
                item.update(state="paused", start_at=retry,
                            message=f"out of GPU memory (other programs are using it), retry {item['gpu_busy']}/{GPU_BUSY_RETRIES} "
                                    f"at {time.strftime('%H:%M', time.localtime(retry))}")
                note(jid, "out of GPU memory, will retry at " + time.strftime("%H:%M", time.localtime(retry)))
        elif code is None:
            item["crashes"] = item.get("crashes", 0) + 1
            if item["crashes"] >= MAX_CRASHES:
                item.update(state="failed", message=f"died {MAX_CRASHES} times without finishing", ended=now)
            else:
                item.update(state="paused", message="interrupted (reboot or power loss), will resume")
        else:
            item.update(state="failed", message=f"exit code {code}, see the log", ended=now)

        if item["state"] in ("failed", "cancelled"):
            for later in state["queue"]:
                if later["batch"] == item["batch"] and later["state"] in ("queued", "paused"):
                    later.update(state="skipped", message=f"{item['step']} did not finish")


def resumable(item):
    return any(s["id"] == item["step"] and s.get("resumable") for s in steps())


def save_grace(config):
    """Seconds a resumable step gets to finish its current training step and save a checkpoint."""
    return max(5, config["schedule"]["lead_minutes"] - 2) * 60


def tick(state, config, now):
    settle(state, now)
    sched = with_pauses(config, now)
    busy = must_be_free(sched, now)
    active = [i for i in state["queue"] if i["state"] in ACTIVE]

    if active:
        item = active[0]
        if busy and item["state"] == "running":
            can_resume = resumable(item)
            grace = max(1, sched["lead_minutes"] - 2) * 60 if can_resume else 0
            p = pause_near(sched, now)
            note(item["id"], f"scheduled pause {hhmm(p['start'], sched)}-{hhmm(p['end'], sched)} is near, pausing"
                 if p else "blocked hours are near, pausing")
            open(os.path.join(job_dir(item["id"]), "pause"), "w").close()
            if not can_resume:
                kill_job(item["id"], signal.SIGTERM)
                grace = 30
            item.update(state="pausing", kill_at=now + grace,
                        message=f"saving before the scheduled pause at {hhmm(p['start'], sched)}" if p else "saving before blocked hours")
        return

    if busy:
        return
    if any(i.get("held") and i["state"] not in FINISHED for i in state["queue"]):
        return  # paused by you: nothing starts until you resume it
    seen = set()
    for item in state["queue"]:
        if item["state"] in FINISHED:
            continue
        first_of_batch = item["batch"] not in seen
        seen.add(item["batch"])
        # steps of one batch run strictly in order
        if first_of_batch and (item.get("start_at") or 0) <= now:
            start(item, config)
            return


def cmd_add(args):
    known = {s["id"] for s in steps()}
    bad = [s for s in args["steps"] if s not in known]
    if bad or not args["steps"]:
        raise SystemExit(f"unknown steps: {bad}")
    batch = uuid.uuid4().hex[:8]
    with locked_state() as state:
        now = time.time()
        settle(state, now)
        # A training step has one checkpoint, so it can only be in the queue once.
        for item in state["queue"]:
            if item["state"] in FINISHED or item["step"] not in args["steps"] or not resumable(item):
                continue
            waiting = item["state"] in ("queued", "paused") and (item.get("start_at") or 0) > now
            if args["steps"] == [item["step"]] and not args.get("start_at") and waiting and not item.get("held"):
                item.update(start_at=None, message="")  # Run on a step that waits to retry: try now
                tick(state, read_json(CONFIG, DEFAULT_CONFIG), now)
                return
            title = next(s["title"] for s in steps() if s["id"] == item["step"])
            hint = "Press Resume on it." if item.get("held") else \
                "It carries on by itself. To add it again, remove that entry first."
            raise SystemExit(f"{title} is already in the queue. {hint}")
        for step in args["steps"]:
            state["queue"].append({"id": uuid.uuid4().hex[:12], "batch": batch, "step": step,
                                   "state": "queued", "start_at": args.get("start_at"), "message": ""})
        tick(state, read_json(CONFIG, DEFAULT_CONFIG), time.time())


def cmd_stop(args):
    now = time.time()
    with locked_state() as state:
        settle(state, now)
        target = next((i for i in state["queue"] if i["id"] == args["id"]), None)
        if not target:
            raise SystemExit("no such job")
        if target["state"] == "stopping":
            pass
        elif target["state"] in ACTIVE and resumable(target):
            # Same as a pause: it finishes the current training step and saves a checkpoint,
            # so adding the step again later resumes from there.
            open(os.path.join(job_dir(target["id"]), "pause"), "w").close()
            kill_at = target.get("kill_at", 0) if target["state"] == "pausing" else now + save_grace(read_json(CONFIG, DEFAULT_CONFIG))
            target.update(state="stopping", kill_at=kill_at, message="saving a checkpoint, then stopping")
            note(target["id"], "stop requested, saving a checkpoint first")
        elif target["state"] in ACTIVE:
            kill_job(target["id"], signal.SIGTERM)
            target.update(state="stopping", kill_at=now + 10, message="stopping")
            note(target["id"], "stop requested")
        elif target["state"] in ("queued", "paused"):
            target.update(state="cancelled", message="removed by you", ended=now)
            for later in state["queue"]:
                if later["batch"] == target["batch"] and later["state"] in ("queued", "paused"):
                    later.update(state="skipped", message=f"{target['step']} was removed")


def cmd_pause(args):
    """Pause a running training step: it saves a checkpoint and waits until you resume it.
    Nothing else in the queue starts meanwhile, so the GPUs stay free."""
    now = time.time()
    with locked_state() as state:
        settle(state, now)
        target = next((i for i in state["queue"] if i["id"] == args["id"]), None)
        if not target:
            raise SystemExit("no such job")
        if not resumable(target):
            raise SystemExit(f"{target['step']} cannot pause and resume. Stop it instead.")
        if target["state"] == "running":
            open(os.path.join(job_dir(target["id"]), "pause"), "w").close()
            target.update(state="pausing", held=True, kill_at=now + save_grace(read_json(CONFIG, DEFAULT_CONFIG)),
                          message="saving a checkpoint, then pausing")
            note(target["id"], "pause requested")
        elif target["state"] in ("pausing", "paused"):
            target["held"] = True
            if target["state"] == "paused":
                target["message"] = "paused by you"
        else:
            raise SystemExit(f"cannot pause a {target['state']} job")


def cmd_resume(args):
    now = time.time()
    with locked_state() as state:
        settle(state, now)
        target = next((i for i in state["queue"] if i["id"] == args["id"]), None)
        if not target:
            raise SystemExit("no such job")
        if not target.get("held"):
            raise SystemExit("this job is not paused by you")
        target.pop("held", None)
        if target["state"] == "paused":
            target["message"] = "resuming"
            note(target["id"], "resume requested")
        tick(state, read_json(CONFIG, DEFAULT_CONFIG), now)


def hhmm(epoch, schedule):
    return datetime.fromtimestamp(epoch, zone(schedule["tz"])).strftime("%H:%M")


def cmd_pauses(args):
    """Quiet times, e.g. a meeting. One-off: {"action": "add", "start": epoch, "end": epoch}.
    Repeating: {"action": "add_weekly", "start": "07:00", "end": "09:00", "days": [0, 1]} (Mon=0),
    {"action": "update_weekly", "id", "days"/"on"/"start"/"end"}. {"action": "remove", "id"} removes
    either; with a "weekly-id:date" occurrence id it skips only that day. Training starts pausing lead_minutes before `start`, so the
    GPUs are already quiet then, and carries on at the first tick at or after `end`."""
    now = time.time()
    with locked_state() as state:
        config = read_json(CONFIG, DEFAULT_CONFIG)
        pauses = [p for p in config.get("pauses", []) if p["end"] > now]
        weekly = config.get("weekly", [])
        skip = [k for k in config.get("skip", []) if k["until"] > now]
        action = args.get("action")
        if action in ("add_weekly", "update_weekly"):
            w = next((x for x in weekly if x["id"] == args.get("id")), None) if action == "update_weekly" else \
                {"id": uuid.uuid4().hex[:8], "on": True}
            if w is None:
                raise SystemExit("That repeating pause no longer exists. Refresh and try again.")
            for k in ("start", "end"):
                if k in args or action == "add_weekly":
                    if not HHMM.match(str(args.get(k, ""))):
                        raise SystemExit("Times must look like 07:00.")
                    w[k] = args[k]
            if w["start"] == w["end"]:
                raise SystemExit("The pause must end at a different time than it starts.")
            if "days" in args or action == "add_weekly":
                days = sorted({int(d) for d in args.get("days") or [] if str(d).isdigit() and 0 <= int(d) <= 6})
                if not days:
                    raise SystemExit("Pick at least one day.")
                w["days"] = days
            if "on" in args:
                w["on"] = bool(args["on"])
            if action == "add_weekly":
                weekly.append(w)
        elif action == "remove" and ":" in str(args.get("id")):
            # one occurrence of a repeating pause ("End now" or "Skip"): the rest of the week stays
            occ = next((p for p in weekly_windows(config, now) if p["id"] == args["id"]), None)
            if occ:
                skip.append({"id": occ["id"], "until": occ["end"]})
        elif action == "remove" and any(x["id"] == args.get("id") for x in weekly):
            weekly = [x for x in weekly if x["id"] != args["id"]]
        elif action == "add":
            try:
                start, end = int(args["start"]), int(args["end"])
            except (KeyError, TypeError, ValueError):
                raise SystemExit("start and end must be times")
            start = max(start, int(now))  # "from now"
            if end <= start:
                raise SystemExit("The pause must end after it starts, and in the future.")
            if end - start > 14 * 86400:
                raise SystemExit("A scheduled pause can be at most 14 days long.")
            pauses.append({"id": uuid.uuid4().hex[:8], "start": start, "end": end})
            pauses.sort(key=lambda p: p["start"])
        elif action == "remove":
            pauses = [p for p in pauses if p["id"] != args.get("id")]
        else:
            raise SystemExit("unknown action")
        config.update(pauses=pauses, weekly=weekly, skip=skip)
        write_json(CONFIG, config)
        tick(state, config, now)


def cmd_clear(_):
    with locked_state() as state:
        state["queue"] = [i for i in state["queue"] if i["state"] not in FINISHED]


def cmd_config(args):
    with locked_state() as state:
        config = read_json(CONFIG, DEFAULT_CONFIG)
        if "schedule" in args:
            s = args["schedule"]
            zone(s["tz"])
            grid = s["blocked"]
            if len(grid) != 7 or any(len(d) != 48 or set(d) - {"0", "1"} for d in grid):
                raise SystemExit("blocked must be 7 strings of 48 0/1 characters")
            config["schedule"] = {"tz": s["tz"], "lead_minutes": min(120, max(3, int(s["lead_minutes"]))), "blocked": grid}
        if "profile" in args:
            config["profile"] = args["profile"]
        write_json(CONFIG, config)
        tick(state, config, time.time())


def gpu_info():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=8)
        return [l.strip() for l in out.stdout.splitlines() if l.strip()] if out.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        return []


# ---- Other programs on the GPUs (e.g. musicgen under pm2, whisper as a systemd service) ----
# Found automatically from nvidia-smi and remembered in services.json, so a stopped one keeps
# its Start button. Only remembered pm2 apps and systemd services can be stopped or started.
SERVICES = os.path.join(HOME, "services.json")
NEVER = ("cron.service", "ssh.service", "sshd.service", "gdm.service", "gdm3.service", "lightdm.service",
         "sddm.service", "display-manager.service", "dbus.service", "nvidia-persistenced.service")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.@-]{1,80}$")


@contextmanager
def locked_services():
    """services.json, saved again if it was changed. The app's status polls and its buttons can overlap."""
    os.makedirs(HOME, exist_ok=True)
    with open(os.path.join(HOME, "services.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        known = read_json(SERVICES, {})
        before = json.dumps(known, sort_keys=True)
        yield known
        if json.dumps(known, sort_keys=True) != before:
            write_json(SERVICES, known)


def run_cmd(args, input_text=None, timeout=30):
    try:
        r = subprocess.run(args, input=input_text, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def gpu_apps():
    """{pid: MiB} for every process using a GPU."""
    code, out, _ = run_cmd(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"], timeout=8)
    apps = {}
    for line in out.splitlines() if code == 0 else []:
        try:
            pid, mem = (int(x) for x in line.split(","))
            apps[pid] = apps.get(pid, 0) + mem
        except ValueError:
            pass
    return apps


def proc_read(pid, name):
    try:
        with open(f"/proc/{pid}/{name}", "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def ancestors(pid):
    seen = []
    while pid > 1 and pid not in seen and len(seen) < 50:
        seen.append(pid)
        stat = proc_read(pid, "stat")
        try:
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            break
    return seen


def pm2_apps():
    """[{name, status, pid}] from pm2, or [] when pm2 is not installed."""
    code, out, _ = run_cmd(["pm2", "jlist"], timeout=20)
    start = out.find("\n[") + 1 if not out.startswith("[") else 0  # pm2 may print warnings first
    try:
        items = json.loads(out[start:]) if code == 0 else []
    except ValueError:
        return []
    return [{"name": a.get("name", ""), "status": a.get("pm2_env", {}).get("status", ""), "pid": a.get("pid") or 0}
            for a in items]


def unit_of(pid):
    """("system"|"user", "name.service") from the process's cgroup, or None."""
    cg = proc_read(pid, "cgroup").strip().split("::")[-1]
    parts = cg.split("/")
    units = [p for p in parts if p.endswith(".service")]
    if not units:
        return None
    unit = units[-1]
    scope = "user" if "user@" in cg and not unit.startswith("user@") else "system"
    return scope, unit


def discover(known):
    apps = gpu_apps()
    pm2 = pm2_apps()
    pm2_by_pid = {a["pid"]: a["name"] for a in pm2 if a["pid"]}
    for pid in apps:
        if "MVI_JOB=" in proc_read(pid, "environ"):
            continue  # our own training
        chain = ancestors(pid)
        name = next((pm2_by_pid[p] for p in chain if p in pm2_by_pid), None)
        if name and SAFE_NAME.match(name):
            known.setdefault(f"pm2:{name}", {"kind": "pm2", "name": name})
            continue
        u = unit_of(pid)
        if u and SAFE_NAME.match(u[1]) and u[1] not in NEVER and not u[1].startswith(("pm2-", "user@", "systemd-")):
            kind = "systemd" if u[0] == "system" else "systemd-user"
            known.setdefault(f"{kind}:{u[1]}", {"kind": kind, "name": u[1]})
    return apps, pm2


def is_running(s, pm2):
    if s["kind"] == "pm2":
        return any(a["name"] == s["name"] and a["status"] == "online" for a in pm2)
    user = ["--user"] if s["kind"] == "systemd-user" else []
    _, out, _ = run_cmd(["systemctl", *user, "is-active", s["name"]], timeout=10)
    return out.strip() == "active"


def service_view(sid, s, apps, pm2, saved):
    pids = {a["pid"] for a in pm2 if s["kind"] == "pm2" and a["name"] == s["name"] and a["pid"]}
    running = is_running(s, pm2)
    held = bool(s.get("held")) and not running  # started by hand on the PC: no longer held
    boot = boot_state(s, saved)
    mem = 0
    for pid, mib in apps.items():
        if s["kind"] == "pm2":
            if pids & set(ancestors(pid)):
                mem += mib
        elif (unit_of(pid) or ("", ""))[1] == s["name"]:
            mem += mib
    label = s["name"][:-8] if s["name"].endswith(".service") else s["name"]
    return {"id": sid, "kind": s["kind"], "name": s["name"], "label": label, "running": running, "gpu_mib": mem,
            "autostart": s["autostart"] if held and boot is not None else boot, "held": held}


def services_list():
    found = {}
    apps, pm2 = discover(found)
    with locked_services() as known:
        for sid, s in found.items():
            known.setdefault(sid, s)
    saved = pm2_saved()
    return [service_view(sid, s, apps, pm2, saved) for sid, s in sorted(known.items())]


def services_safe():
    try:
        return services_list()
    except Exception as e:  # never let this break the status view
        return [{"id": "", "label": f"could not list GPU programs: {e}", "error": True}]


def systemctl(s, action, args):
    """start/stop/enable/disable a systemd service; system services need sudo."""
    if s["kind"] == "systemd-user":
        return run_cmd(["systemctl", "--user", action, s["name"]], timeout=60)
    code, out, err = run_cmd(["sudo", "-n", "systemctl", action, s["name"]], timeout=60)
    if code != 0 and "password" in err.lower():
        pw = args.get("sudo_password") or ""
        if not pw:
            allow = ", ".join(f"/usr/bin/systemctl {a} {s['name']}" for a in ("start", "stop", "enable", "disable"))
            raise SystemExit(
                f"systemctl {action} {s['name']} needs sudo. Save this PC's password in the app, "
                f"or allow it once on the PC with:\n"
                f"echo \"$USER ALL=(root) NOPASSWD: {allow}\" | sudo tee /etc/sudoers.d/mvi-{s['name'][:-8]}")
        code, out, err = run_cmd(["sudo", "-S", "-p", "", "systemctl", action, s["name"]], input_text=pw + "\n", timeout=60)
        if code != 0 and ("incorrect" in err.lower() or "try again" in err.lower()):
            raise SystemExit("sudo did not accept the saved password for this PC.")
    return code, out, err


def last_line(out, err, fallback):
    text = (err or out).strip()
    return text.splitlines()[-1] if text else fallback


# ---- Starting with the PC ----
# pm2 restores ~/.pm2/dump.pm2 at boot and leaves the entries saved as "stopped" alone. Only the chosen
# program's entry is edited: `pm2 save` would also change what is saved for the other pm2 programs.
def pm2_dump_file():
    return os.path.join(os.environ.get("PM2_HOME") or os.path.expanduser("~/.pm2"), "dump.pm2")


def pm2_saved():
    try:
        saved = read_json(pm2_dump_file(), [])
    except (OSError, ValueError):  # unreadable, or pm2 is writing it right now
        return []
    return [a for a in saved if isinstance(a, dict)] if isinstance(saved, list) else []


def boot_state(s, saved=None):
    """True/False: starts with the PC or not. None: cannot be chosen here."""
    if s["kind"] == "pm2":
        mine = [a for a in (pm2_saved() if saved is None else saved) if a.get("name") == s["name"]]
        return any(a.get("status") != "stopped" for a in mine) if mine else None
    user = ["--user"] if s["kind"] == "systemd-user" else []
    _, out, _ = run_cmd(["systemctl", *user, "is-enabled", s["name"]], timeout=10)
    return {"enabled": True, "disabled": False}.get(out.strip())


def set_boot(s, on, args):
    saved = pm2_saved() if s["kind"] == "pm2" else None  # read once: what is checked here is what is written back
    if boot_state(s, saved) in (on, None):
        return
    if s["kind"] == "pm2":
        for a in saved:
            if a.get("name") == s["name"]:
                a["status"] = "online" if on else "stopped"
        write_json(pm2_dump_file(), saved)
        return
    code, out, err = systemctl(s, "enable" if on else "disable", args)
    if code != 0:
        raise SystemExit("Could not change auto-start: " + last_line(out, err, "systemctl failed"))


def keep_boot_choices():
    """Puts the choices made in the app back after a `pm2 save` on the PC. Runs every minute."""
    with locked_services() as known:
        for s in known.values():
            if s["kind"] == "pm2" and "autostart" in s:
                set_boot(s, s["autostart"] and not s.get("held"), {})



# ---- Whisper watchdog (#12) ----
# whisper's /health answers even when it cannot transcribe (GPU out of memory, a stuck job), and systemd keeps it
# "active". So every few minutes the tick sends a short speech sample to whisper on this PC and checks the words.
# After `fails` failed checks in a row it restarts the service, at most once per `cooldown`. Not while held (Stop
# in the app), and not while it is not running at all (systemd and Start handle that).
WHISPER_CHECK = os.path.join(HOME, "whisper-check.json")
WHISPER_DEFAULTS = {
    "on": True, "service": "whisper.service", "url": "http://127.0.0.1:9000/v1/audio/transcriptions",
    "env_file": "~/whisper/whisper.env", "key_var": "WHISPER_API_KEY",
    "sample": "~/whisper/jfk.wav", "expect": "ask not what your country can do for you",
    "every": 300, "timeout": 30, "fails": 2, "cooldown": 900,
}


def whisper_settings(config):
    return {**WHISPER_DEFAULTS, **(config.get("whisper_check") or {})}


def env_value(path, name):
    try:
        with open(os.path.expanduser(path)) as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k.strip() == name:
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def heard_share(expect, text):
    words = lambda t: re.findall(r"[a-z0-9']+", (t or "").lower())
    want = words(expect)
    got = set(words(text))
    return sum(w in got for w in want) / len(want) if want else 1.0


def whisper_transcribe(w):
    """{ok, ms, text, error}: one real request, the way a phone makes it (multipart, Bearer key)."""
    import urllib.error
    import urllib.request
    try:
        with open(os.path.expanduser(w["sample"]), "rb") as f:
            audio = f.read()
    except OSError:
        return {"ok": None, "ms": None, "text": "", "error": f"no speech sample at {w['sample']}, nothing checked"}
    b = "mvi" + uuid.uuid4().hex
    body = b"".join([
        f'--{b}\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'.encode(),
        f'--{b}\r\nContent-Disposition: form-data; name="language"\r\n\r\nen\r\n'.encode(),
        f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="sample.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode(),
        audio, f"\r\n--{b}--\r\n".encode()])
    headers = {"Content-Type": f"multipart/form-data; boundary={b}"}
    key = env_value(w["env_file"], w["key_var"])
    if key:
        headers["Authorization"] = "Bearer " + key
    t0 = time.time()
    ms = lambda: int((time.time() - t0) * 1000)
    try:
        with urllib.request.urlopen(urllib.request.Request(w["url"], data=body, headers=headers), timeout=w["timeout"]) as r:
            text = (json.loads(r.read().decode("utf-8", "replace")).get("text") or "").strip()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:160].strip()
        return {"ok": False, "ms": ms(), "text": "", "error": f"HTTP {e.code}" + (f": {detail}" if detail else "")}
    except (OSError, ValueError) as e:  # refused, timed out, not JSON
        reason = getattr(e, "reason", None) or e
        return {"ok": False, "ms": ms(), "text": "", "error": "no answer within %ss" % w["timeout"] if "timed out" in str(reason) else str(reason)[:160]}
    if heard_share(w["expect"], text) < 0.5:
        return {"ok": False, "ms": ms(), "text": text[:120], "error": f'wrong words: heard "{text[:80]}"' if text else "no words heard in the sample"}
    return {"ok": True, "ms": ms(), "text": text[:120], "error": None}


def whisper_check(config, now, force=False):
    """Runs from tick. Returns the saved result, or None when it was not due or another check is running."""
    w = whisper_settings(config)
    if not w["on"] or not SAFE_NAME.match(w["service"]):
        return None
    os.makedirs(HOME, exist_ok=True)
    with open(os.path.join(HOME, "whisper-check.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None  # the last tick's check is still waiting on whisper
        last = read_json(WHISPER_CHECK, {})
        if not force and now - last.get("at", 0) < w["every"] - 5:
            return None
        known = read_json(SERVICES, {})
        s = next((v for v in known.values() if v["kind"].startswith("systemd") and v["name"] == w["service"]), None)
        if not s:
            return None  # this PC has no whisper (or it never used a GPU here)
        r = {"at": now, "service": w["service"], "fails": 0, "restarted_at": last.get("restarted_at"),
             "restart_error": last.get("restart_error")}
        if s.get("held") or not is_running(s, []):
            r.update(ok=None, ms=None, text="", error="not running, nothing checked")
        else:
            r.update(whisper_transcribe(w))
            r["fails"] = (last.get("fails", 0) + 1) if r["ok"] is False else 0
        if r["ok"] is False and r["fails"] >= w["fails"] and now - (last.get("restarted_at") or 0) >= w["cooldown"]:
            code, out, err = (run_cmd(["systemctl", "--user", "restart", w["service"]], timeout=60) if s["kind"] == "systemd-user"
                              else run_cmd(["sudo", "-n", "systemctl", "restart", w["service"]], timeout=60))
            r["restarted_at"] = now
            r["restart_error"] = None if code == 0 else (
                f"restart needs sudo. Allow it once on the PC with: echo \"$USER ALL=(root) NOPASSWD: /usr/bin/systemctl restart {w['service']}\" | sudo tee /etc/sudoers.d/mvi-whisper-restart"
                if "password" in (err or "").lower() else last_line(out, err, "restart failed"))
            print(time.strftime("%F %T"), f"whisper check failed {r['fails']}x ({r['error']}):",
                  "restarted" if code == 0 else "restart failed: " + r["restart_error"], file=sys.stderr)
        if r["ok"] and last.get("ok") is False:
            print(time.strftime("%F %T"), f"whisper check passes again ({r['ms']} ms)", file=sys.stderr)
        write_json(WHISPER_CHECK, r)
        return r


def whisper_check_view():
    r = read_json(WHISPER_CHECK, {})
    return {k: r.get(k) for k in ("at", "ok", "ms", "error", "fails", "restarted_at", "restart_error", "service")} if r else None

def cmd_services(args):
    action, sid = args.get("action"), args.get("id")
    message = ""
    if action in ("start", "stop", "autostart"):
        with locked_services() as known:
            s = known.get(sid)
            if not s or not SAFE_NAME.match(s["name"]):
                raise SystemExit("Unknown program. Refresh the list and try again.")
            boot = boot_state(s)
            if action == "autostart":
                if boot is None:
                    raise SystemExit(f"{s['name']} is not in pm2's saved list. Run `pm2 save` on the PC once, then try again."
                                     if s["kind"] == "pm2" else f"systemd does not let {s['name']} be turned on or off at startup.")
                on = bool(args.get("on"))
                held = bool(s.get("held")) and not is_running(s, pm2_apps())
                set_boot(s, on and not held, args)
                s.update(autostart=on, held=held)
                message = "auto-start " + ("on" if on else "off")
            else:
                code, out, err = run_cmd(["pm2", action, s["name"]], timeout=60) if s["kind"] == "pm2" else systemctl(s, action, args)
                if code != 0:
                    raise SystemExit(last_line(out, err, f"{action} failed"))
                if boot is not None:
                    # Stop holds: it stays stopped across restarts until Start, which brings the auto-start choice back.
                    auto = s["autostart"] if s.get("held") else boot
                    held = action == "stop"
                    set_boot(s, auto and not held, args)
                    s.update(autostart=auto, held=held)
                message = f"{action} sent"
        if action != "autostart":
            time.sleep(3 if action == "stop" else 1)  # let the GPU memory be released
    elif action == "forget":
        with locked_services() as known:
            known.pop(sid, None)
    print(json.dumps({"services": with_whisper_check(services_list()), "message": message}))


def tail(path, max_bytes=40000):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - max_bytes))
            return f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return ""


def cmd_status(args):
    now = time.time()
    with locked_state() as state:
        settle(state, now)
        queue = state["queue"]
    config = read_json(CONFIG, DEFAULT_CONFIG)
    sched = with_pauses(config, now)
    config["upcoming"] = sched["pauses"]  # one-off and repeating, as concrete windows
    config["pauses"] = [p for p in config.get("pauses", []) if p["end"] > now]
    config.setdefault("weekly", [])
    log_id = args.get("log")
    if not log_id:
        started = [i for i in queue if i.get("started")]
        log_id = max(started, key=lambda i: i["started"])["id"] if started else None
    results = {}
    rdir = os.path.join(HOME, "work", "results")
    for name in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
        results[name] = tail(os.path.join(rdir, name), 60000)
    can_resume = {s["id"] for s in steps() if s.get("resumable")}
    for i in queue:
        i["resumable"] = i["step"] in can_resume
    print(json.dumps({
        "queue": queue, "config": config, "now": now, "blocked": blocked_at(sched, now),
        "must_be_free": must_be_free(sched, now), "next_change": next_change(sched, now),
        "gpus": gpu_info(), "log_id": log_id,
        "log": tail(os.path.join(job_dir(log_id), "log.txt")) if log_id and log_id.isalnum() else "",
        "results": results, "services": with_whisper_check(services_safe()),
    }))


def with_whisper_check(services):
    try:
        c = whisper_check_view()
    except (OSError, ValueError):
        c = None
    for v in services:
        if c and v.get("name") == c.get("service"):
            v["check"] = c
    return services


def crontab_lines():
    out = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return [l for l in out.stdout.splitlines() if CRON_MARK not in l] if out.returncode == 0 else []


def cmd_install_cron(_):
    os.makedirs(JOBS, exist_ok=True)
    if not os.path.exists(CONFIG):
        write_json(CONFIG, DEFAULT_CONFIG)
    line = f'* * * * * /usr/bin/env python3 "{os.path.join(HOME, "agent.py")}" tick >> "{os.path.join(HOME, "cron.log")}" 2>&1 {CRON_MARK}'
    subprocess.run(["crontab", "-"], input="\n".join(crontab_lines() + [line]) + "\n", text=True, check=True)
    print("agent installed in " + HOME + ", scheduler runs every minute (user crontab)")


def cmd_tick(_):
    with locked_state() as state:
        tick(state, read_json(CONFIG, DEFAULT_CONFIG), time.time())
    keep_boot_choices()
    whisper_check(read_json(CONFIG, DEFAULT_CONFIG), time.time())  # after the state lock: it can wait on whisper


def cmd_whisper_check(_):
    """Check whisper now, from a shell on the PC: agent.py whisper-check"""
    print(json.dumps(whisper_check(read_json(CONFIG, DEFAULT_CONFIG), time.time(), force=True)))


if __name__ == "__main__":
    commands = {"add": cmd_add, "stop": cmd_stop, "pause": cmd_pause, "resume": cmd_resume, "pauses": cmd_pauses, "clear": cmd_clear, "config": cmd_config,
                "status": cmd_status, "services": cmd_services, "install-cron": cmd_install_cron, "tick": cmd_tick,
                "whisper-check": cmd_whisper_check}
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in commands:
        raise SystemExit("usage: agent.py " + "|".join(commands))
    raw = "" if name in ("tick", "install-cron", "whisper-check") or sys.stdin.isatty() else sys.stdin.read()
    commands[name](json.loads(raw) if raw.strip() else {})
