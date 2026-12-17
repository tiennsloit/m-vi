#!/usr/bin/env python3
"""m-vi agent. Lives in ~/.mvi on each PC, stdlib only.

cron runs `agent.py tick` every minute: it starts the next queued step when the PC
is free and pauses the running one before a blocked period begins. The desktop app
talks to it over SSH with the other commands, so the app does not need to stay open.
"""
import fcntl
import json
import os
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


def blocked_at(schedule, epoch):
    t = datetime.fromtimestamp(epoch, zone(schedule["tz"]))
    return schedule["blocked"][t.weekday()][t.hour * 2 + t.minute // 30] == "1"


def must_be_free(schedule, now):
    """True if `now` or any moment in the next lead_minutes is blocked."""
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
    t = (int(now) // 1800 + 1) * 1800
    for _ in range(48 * 8):
        if blocked_at(schedule, t) != cur:
            return t
        t += 1800
    return None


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
        elif item["state"] == "pausing" or code == PAUSED_EXIT:
            item.update(state="paused", message="paused for blocked hours")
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


def tick(state, config, now):
    settle(state, now)
    sched = config["schedule"]
    busy = must_be_free(sched, now)
    active = [i for i in state["queue"] if i["state"] in ACTIVE]

    if active:
        item = active[0]
        if busy and item["state"] == "running":
            resumable = any(s["id"] == item["step"] and s.get("resumable") for s in steps())
            grace = max(1, sched["lead_minutes"] - 2) * 60 if resumable else 0
            note(item["id"], "blocked hours are near, pausing")
            open(os.path.join(job_dir(item["id"]), "pause"), "w").close()
            if not resumable:
                kill_job(item["id"], signal.SIGTERM)
                grace = 30
            item.update(state="pausing", kill_at=now + grace, message="saving before blocked hours")
        return

    if busy:
        return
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
        if target["state"] in ACTIVE:
            kill_job(target["id"], signal.SIGTERM)
            target.update(state="stopping", kill_at=now + 10, message="stopping")
            note(target["id"], "stop requested")
        elif target["state"] in ("queued", "paused"):
            target.update(state="cancelled", message="removed by you", ended=now)
            for later in state["queue"]:
                if later["batch"] == target["batch"] and later["state"] in ("queued", "paused"):
                    later.update(state="skipped", message=f"{target['step']} was removed")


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
    sched = config["schedule"]
    log_id = args.get("log")
    if not log_id:
        started = [i for i in queue if i.get("started")]
        log_id = max(started, key=lambda i: i["started"])["id"] if started else None
    results = {}
    rdir = os.path.join(HOME, "work", "results")
    for name in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
        results[name] = tail(os.path.join(rdir, name), 60000)
    print(json.dumps({
        "queue": queue, "config": config, "now": now, "blocked": blocked_at(sched, now),
        "must_be_free": must_be_free(sched, now), "next_change": next_change(sched, now),
        "gpus": gpu_info(), "log_id": log_id,
        "log": tail(os.path.join(job_dir(log_id), "log.txt")) if log_id and log_id.isalnum() else "",
        "results": results,
    }))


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


if __name__ == "__main__":
    commands = {"add": cmd_add, "stop": cmd_stop, "clear": cmd_clear, "config": cmd_config,
                "status": cmd_status, "install-cron": cmd_install_cron, "tick": cmd_tick}
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in commands:
        raise SystemExit("usage: agent.py " + "|".join(commands))
    raw = "" if name in ("tick", "install-cron") or sys.stdin.isatty() else sys.stdin.read()
    commands[name](json.loads(raw) if raw.strip() else {})
