// SSH access to a training PC with the ssh2 library (pure JavaScript), so it works the same on macOS and Windows.
// Login: the password when one is set, otherwise the SSH agent and the usual key files in ~/.ssh.
// Host keys are trusted on first use and pinned in known_hosts.json; a changed key is refused, like OpenSSH.
const { Client } = require("ssh2");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

const REMOTE_DIR = path.join(__dirname, "..", "remote");

function problemWith(c) {
  if (!/^[A-Za-z0-9][A-Za-z0-9.:_-]*$/.test(c.host || "")) return "Enter the server IP address or domain.";
  if (!/^[A-Za-z_][A-Za-z0-9._-]*$/.test(c.user || "")) return "Enter the username.";
  if (!Number.isInteger(c.port) || c.port < 1 || c.port > 65535) return "The port must be a number from 1 to 65535.";
  return null;
}

function keyFiles() {
  const dir = path.join(os.homedir(), ".ssh");
  for (const name of ["id_ed25519", "id_ecdsa", "id_rsa"]) {
    try {
      const text = fs.readFileSync(path.join(dir, name), "utf8");
      if (!/ENCRYPTED/.test(text)) return text; // a key with a passphrase needs the agent instead
    } catch {}
  }
  return null;
}

function agentPath() {
  if (process.platform === "win32") return "\\\\.\\pipe\\openssh-ssh-agent";
  return process.env.SSH_AUTH_SOCK || null;
}

// Settings from ~/.ssh/config, as OpenSSH resolves them (`ssh -G`): HostName and ProxyCommand,
// e.g. `ProxyCommand cloudflared access ssh --hostname %h` for a Cloudflare Tunnel.
// No ssh client on this computer (or no config): connect directly.
function sshConfig(c) {
  const { spawnSync } = require("child_process");
  const r = spawnSync(process.platform === "win32" ? "ssh.exe" : "ssh",
    ["-G", "-p", String(c.port), "-l", c.user, c.host], { encoding: "utf8", timeout: 5000, windowsHide: true });
  const out = { hostname: c.host, proxy: null };
  if (r.status !== 0 || !r.stdout) return out;
  for (const line of r.stdout.split("\n")) {
    const i = line.indexOf(" ");
    const k = line.slice(0, i).toLowerCase(), v = line.slice(i + 1).trim();
    if (k === "hostname" && v) out.hostname = v;
    if (k === "proxycommand" && v && v.toLowerCase() !== "none") out.proxy = v;
  }
  if (out.proxy) {
    out.proxy = out.proxy.replace(/%(.)/g, (m, t) =>
      ({ h: out.hostname, p: String(c.port), r: c.user, n: c.host, "%": "%" })[t] ?? m);
  }
  return out;
}

// Runs the ProxyCommand and gives ssh2 its stdin/stdout as the connection.
function proxySocket(command, onError) {
  const { spawn } = require("child_process");
  const { Duplex } = require("stream");
  const extra = process.platform === "win32" ? [] : ["/opt/homebrew/bin", "/usr/local/bin"];
  const env = { ...process.env, PATH: [process.env.PATH, ...extra].filter(Boolean).join(path.delimiter) };
  const child = process.platform === "win32"
    ? spawn("cmd.exe", ["/d", "/s", "/c", command], { env, windowsHide: true })
    : spawn("/bin/sh", ["-c", command], { env });
  let errText = "";
  child.stderr.on("data", (d) => (errText = (errText + d).slice(-2000)));
  const sock = new Duplex({
    read() {},
    write(chunk, enc, cb) { child.stdin.write(chunk, enc, cb); },
    final(cb) { child.stdin.end(); cb(); },
    destroy(err, cb) { child.kill(); cb(err); },
  });
  child.stdout.on("data", (d) => sock.push(d));
  child.stdout.on("end", () => sock.push(null));
  child.stdin.on("error", () => {});
  child.on("error", (e) => onError(new Error(`Could not start the ProxyCommand from ~/.ssh/config (${e.message}).`)));
  child.on("exit", (code) => {
    if (code) onError(new Error(`The ProxyCommand from ~/.ssh/config stopped: ${errText.trim().split("\n").pop() || `exit code ${code}`}`));
  });
  return { sock, child };
}

class HostKeyChanged extends Error {}

function hostVerifier(c, dataDir) {
  const file = path.join(dataDir, "known_hosts.json");
  const id = `${c.host}:${c.port}`;
  return (key) => {
    const fp = "SHA256:" + crypto.createHash("sha256").update(key).digest("base64").replace(/=+$/, "");
    let known = {};
    try { known = JSON.parse(fs.readFileSync(file, "utf8")); } catch {}
    if (!known[id]) {
      known[id] = fp;
      fs.writeFileSync(file, JSON.stringify(known, null, 2), { mode: 0o600 });
      return true;
    }
    return known[id] === fp;
  };
}

function friendly(err, c, dataDir) {
  const m = String(err && (err.message || err));
  if (err && err.level === "client-authentication") return c.password ? "Wrong username or password." : "Login refused. Enter the password (or set up an SSH key).";
  if (/Host denied|verification failed/i.test(m)) return `This PC's SSH host key changed. If you reinstalled it, remove "${c.host}:${c.port}" from ${path.join(dataDir, "known_hosts.json")} and connect again.`;
  if (/ENOTFOUND|EAI_AGAIN/.test(m)) return `Cannot find "${c.host}". Check the domain or IP.`;
  if (/ETIMEDOUT|EHOSTUNREACH|ENETUNREACH|Timed out/i.test(m)) return `${c.host} did not answer. Is the PC on, and are you on the same network or VPN?`;
  if (/ECONNREFUSED/.test(m)) return `${c.host} refused the connection on port ${c.port}. Is SSH installed there? (sudo apt install openssh-server)`;
  return m.trim() || "SSH failed.";
}

function remoteError(stderr, stdout) {
  const t = stderr || stdout;
  if (/agent\.py.*No such file/i.test(t)) return "The agent is not installed on this PC yet. Press Install / update agent.";
  if (/python3: (command )?not found/i.test(t)) return "python3 is missing on this PC (sudo apt install python3).";
  return t.trim().split("\n").slice(-4).join("\n") || "The command failed on the PC.";
}

function run(c, dataDir, command, input = "", timeoutMs = 30000) {
  const bad = problemWith(c);
  if (bad) return Promise.reject(new Error(bad));
  return new Promise((resolve, reject) => {
    const conn = new Client();
    let settled = false, proxy = null;
    const finish = (fn, v) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      conn.end();
      if (proxy) setTimeout(() => proxy.child.kill(), 1000);
      fn(v);
    };
    const timer = setTimeout(() => finish(reject, new Error(`${c.host} did not answer in time.`)), timeoutMs);
    conn.on("ready", () => {
      conn.exec(command, (err, stream) => {
        if (err) return finish(reject, new Error(friendly(err, c, dataDir)));
        let out = "", errOut = "";
        stream.setEncoding("utf8");
        stream.stderr.setEncoding("utf8");
        stream.on("data", (d) => (out += d));
        stream.stderr.on("data", (d) => (errOut += d));
        stream.on("close", (code) => {
          if (code === 0) finish(resolve, out);
          else finish(reject, new Error(remoteError(errOut, out)));
        });
        stream.end(input);
      });
    });
    conn.on("error", (err) => finish(reject, new Error(friendly(err, c, dataDir))));
    const cfg = sshConfig(c);
    const opts = {
      host: cfg.hostname, port: c.port, username: c.user, readyTimeout: cfg.proxy ? 30000 : 12000, keepaliveInterval: 10000,
      hostVerifier: hostVerifier(c, dataDir),
    };
    if (cfg.proxy) {
      proxy = proxySocket(cfg.proxy, (e) => finish(reject, e));
      opts.sock = proxy.sock;
    }
    if (c.password) {
      Object.assign(opts, { password: c.password, tryKeyboard: true });
      conn.on("keyboard-interactive", (_n, _i, _l, prompts, reply) => reply(prompts.map(() => c.password)));
    } else {
      const agent = agentPath(), key = keyFiles();
      if (agent) opts.agent = agent;
      if (key) opts.privateKey = key;
    }
    conn.connect(opts);
  });
}

function agentFiles() {
  const files = {};
  const walk = (rel) => {
    for (const e of fs.readdirSync(path.join(REMOTE_DIR, rel), { withFileTypes: true })) {
      const r = path.posix.join(rel, e.name);
      if (e.name === "__pycache__" || e.name.startsWith(".")) continue;
      if (e.isDirectory()) walk(r);
      else files[r] = fs.readFileSync(path.join(REMOTE_DIR, r), "utf8");
    }
  };
  walk("");
  return files;
}

// Writes each file atomically into ~/.mvi. Fixed program; the files arrive as JSON on stdin.
const INSTALLER = `python3 -c '
import json, os, sys
home = os.path.expanduser("~/.mvi")
for rel, text in json.load(sys.stdin).items():
    dst = os.path.join(home, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst + ".new", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(dst + ".new", dst)
' && python3 ~/.mvi/agent.py install-cron`;

async function install(c, dataDir) {
  return run(c, dataDir, INSTALLER, JSON.stringify(agentFiles()), 60000);
}

const COMMANDS = new Set(["add", "stop", "pause", "resume", "pauses", "clear", "config", "status", "services"]);

async function agent(c, dataDir, command, payload) {
  if (!COMMANDS.has(command)) throw new Error("unknown agent command");
  const out = await run(c, dataDir, `python3 ~/.mvi/agent.py ${command}`, JSON.stringify(payload || {}));
  return command === "status" || command === "services" ? JSON.parse(out) : out;
}

module.exports = { install, agent, problemWith };
