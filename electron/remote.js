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

// Cloudflare's proxy only passes web traffic, so plain SSH to a host behind it times out.
const CLOUDFLARE_V4 = ["173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
  "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15",
  "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22"];
function inCidr(ip, cidr) {
  const n = (a) => a.split(".").reduce((x, o) => x * 256 + Number(o), 0);
  const [base, bits] = cidr.split("/");
  const size = 2 ** (32 - Number(bits));
  return Math.floor(n(ip) / size) === Math.floor(n(base) / size);
}
async function behindCloudflare(host) {
  try {
    const addrs = await require("dns").promises.lookup(host, { all: true, family: 4 });
    return addrs.length > 0 && addrs.every((a) => CLOUDFLARE_V4.some((r) => inCidr(a.address, r)));
  } catch { return false; }
}
function cloudflareHint(c) {
  return `${c.host} is behind Cloudflare, which blocks plain SSH. It needs a Cloudflare Tunnel: install cloudflared and add this to ~/.ssh/config on this Mac user, then press Save & connect:\n` +
    `Host ${c.host}\n  User ${c.user}\n  ProxyCommand cloudflared access ssh --hostname %h\n` +
    `(~/.ssh/config is per macOS user, so a setup made under another Mac user is not seen here.)`;
}

function findCloudflared() {
  const { spawnSync } = require("child_process");
  const win = process.platform === "win32";
  const known = win ? [] : ["/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared"];
  for (const p of known) if (fs.existsSync(p)) return p;
  const r = spawnSync(win ? "where" : "which", ["cloudflared"], { encoding: "utf8", windowsHide: true });
  const first = r.status === 0 ? r.stdout.split(/\r?\n/)[0].trim() : "";
  return first || null;
}

// Adds the Cloudflare Tunnel entry for this host to ~/.ssh/config (appends; never edits existing lines).
function setupTunnel(c) {
  const bad = problemWith(c);
  if (bad) throw new Error(bad);
  const cf = findCloudflared();
  if (!cf) throw new Error(`cloudflared is not installed on this computer. Install it first (macOS: brew install cloudflared), then press Fix SSH setup again.`);
  const dir = path.join(os.homedir(), ".ssh"), file = path.join(dir, "config");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  let text = "";
  try { text = fs.readFileSync(file, "utf8"); } catch {}
  const has = text.split(/\r?\n/).some((l) => /^\s*Host\s+/i.test(l) && l.trim().split(/\s+/).slice(1).includes(c.host));
  if (has) throw new Error(`~/.ssh/config already has an entry for ${c.host}, but it has no ProxyCommand. Edit it by hand.`);
  const cmd = /\s/.test(cf) ? `"${cf}"` : cf;
  const block = `\n# added by m-vi Deploy: ${c.host} through Cloudflare Tunnel\nHost ${c.host}\n  User ${c.user}\n  ProxyCommand ${cmd} access ssh --hostname %h\n`;
  fs.appendFileSync(file, (text && !text.endsWith("\n") ? "\n" : "") + block, { mode: 0o600 });
  return `Added ${c.host} to ~/.ssh/config.`;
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
    // A timeout with no ProxyCommand on a Cloudflare host: say why, instead of "is the PC on?".
    const explain = async (err) => {
      const msg = friendly(err, c, dataDir);
      if (!hasProxy && /did not answer/.test(msg) && await behindCloudflare(c.host)) return cloudflareHint(c);
      return msg;
    };
    let hasProxy = false;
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
    conn.on("error", async (err) => finish(reject, new Error(await explain(err))));
    const cfg = sshConfig(c);
    hasProxy = !!cfg.proxy;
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

module.exports = { install, agent, problemWith, setupTunnel };
