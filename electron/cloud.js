// Settings sync through S3, with the machine's own `aws configure` credentials (aws CLI).
//
// One private, versioned bucket per AWS account: m-vi-deploy-settings-<account id>, object settings.json.
// Passwords are encrypted before they leave the Mac (AES-256-GCM, "enc:v1:..."). The 32-byte key is a SecureString in
// AWS Parameter Store (KEY_PARAM), made on the first save, so any Mac with the same AWS access can decrypt them,
// while someone who only gets the S3 object sees no password. Same scheme as the QMeet deploy app.
// Cost: a few KB in S3 and a free Standard-tier parameter: effectively $0.
const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

const KEY_PARAM = "/m-vi-deploy/settings-key";
const OBJECT = "settings.json";
const ENC = "enc:v1:";
const FALLBACK_REGION = "ap-southeast-1";
const PATH_EXTRA = process.platform === "win32"
  ? ["C:\\Program Files\\Amazon\\AWSCLIV2"]
  : ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"];

function env() {
  const key = Object.keys(process.env).find((k) => k.toUpperCase() === "PATH") || "PATH";
  const parts = String(process.env[key] || "").split(path.delimiter).filter(Boolean);
  for (const p of PATH_EXTRA) if (!parts.includes(p)) parts.push(p);
  return { ...process.env, [key]: parts.join(path.delimiter), AWS_PAGER: "" };
}

function aws(args) {
  return new Promise((resolve) => {
    let child;
    try { child = spawn(process.platform === "win32" ? "aws.exe" : "aws", args, { env: env(), windowsHide: true }); } catch (e) { return resolve({ code: -1, out: "", err: String(e.message || e) }); }
    let out = "", err = "";
    child.stdout.on("data", (d) => (out += d));
    child.stderr.on("data", (d) => (err += d));
    child.on("error", (e) => resolve({ code: -1, out, err: e.code === "ENOENT" ? (process.platform === "win32" ? "AWS CLI not found. Install it from https://aws.amazon.com/cli/ and run `aws configure`." : "AWS CLI not found. Install it (brew install awscli) and run `aws configure`.") : String(e.message || e) }));
    child.on("close", (code) => resolve({ code, out, err }));
    child.stdin.end();
  });
}

function explain(err) {
  if (/Unable to locate credentials|could not be found|InvalidClientTokenId|SignatureDoesNotMatch/i.test(err)) return "AWS is not set up on this Mac. Run `aws configure` in Terminal with the same AWS access key as your other Mac.";
  if (/ExpiredToken/i.test(err)) return "Your AWS login has expired. Log in again (aws configure or aws sso login).";
  if (/AccessDenied|not authorized/i.test(err)) return "This AWS user is not allowed to do that. It needs S3 (s3:CreateBucket, GetObject, PutObject on m-vi-deploy-settings-*) and Parameter Store (ssm:GetParameter, PutParameter on " + KEY_PARAM + ").";
  if (/Could not connect|EndpointConnectionError/i.test(err)) return "Cannot reach AWS. Check the internet connection.";
  return err.trim().split("\n").slice(-3).join("\n") || "AWS command failed.";
}

let regionCache = null, bucketCache = null, keyCache = null;

async function region() {
  if (regionCache) return regionCache;
  const r = await aws(["configure", "get", "region"]);
  regionCache = (r.code === 0 && r.out.trim()) || FALLBACK_REGION;
  return regionCache;
}

async function bucket() {
  if (bucketCache) return bucketCache;
  const r = await aws(["sts", "get-caller-identity", "--query", "Account", "--output", "text"]);
  if (r.code !== 0) throw new Error(explain(r.err));
  bucketCache = `m-vi-deploy-settings-${r.out.trim()}`;
  return bucketCache;
}

async function ensureBucket() {
  const b = await bucket(), reg = await region();
  const h = await aws(["s3api", "head-bucket", "--bucket", b, "--region", reg]);
  if (h.code === 0) return b;
  if (!/404|Not Found/i.test(h.err)) throw new Error(explain(h.err));
  const create = ["s3api", "create-bucket", "--bucket", b, "--region", reg];
  if (reg !== "us-east-1") create.push("--create-bucket-configuration", `LocationConstraint=${reg}`);
  const c = await aws(create);
  if (c.code !== 0 && !/BucketAlreadyOwnedByYou/.test(c.err)) throw new Error(explain(c.err));
  for (const args of [
    ["s3api", "put-public-access-block", "--bucket", b, "--region", reg, "--public-access-block-configuration",
      "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"],
    ["s3api", "put-bucket-versioning", "--bucket", b, "--region", reg, "--versioning-configuration", "Status=Enabled"],
  ]) {
    const r = await aws(args);
    if (r.code !== 0) throw new Error(explain(r.err));
  }
  return b;
}

async function settingsKey(create) {
  if (keyCache) return keyCache;
  const reg = await region();
  const g = await aws(["ssm", "get-parameter", "--name", KEY_PARAM, "--with-decryption", "--query", "Parameter.Value", "--output", "text", "--region", reg]);
  if (g.code === 0) {
    const k = Buffer.from(g.out.trim(), "base64");
    if (k.length !== 32) throw new Error(`${KEY_PARAM} in Parameter Store is not a 32-byte key.`);
    return (keyCache = k);
  }
  if (!/ParameterNotFound/.test(g.err)) throw new Error(explain(g.err));
  if (!create) return null;
  const fresh = crypto.randomBytes(32);
  const p = await withTempFile(JSON.stringify({ Name: KEY_PARAM, Type: "SecureString", Tier: "Standard", Value: fresh.toString("base64"),
    Description: "m-vi Deploy: encrypts the PC passwords in the settings bucket" }),
  (f) => aws(["ssm", "put-parameter", "--cli-input-json", "file://" + f, "--region", reg]));
  if (p.code !== 0) throw new Error(explain(p.err));
  return (keyCache = fresh);
}

function seal(key, text) {
  const iv = crypto.randomBytes(12), c = crypto.createCipheriv("aes-256-gcm", key, iv);
  const ct = Buffer.concat([c.update(String(text), "utf8"), c.final()]);
  return ENC + Buffer.concat([iv, c.getAuthTag(), ct]).toString("base64");
}

function open(key, s) {
  const b = Buffer.from(String(s).slice(ENC.length), "base64");
  const d = crypto.createDecipheriv("aes-256-gcm", key, b.subarray(0, 12));
  d.setAuthTag(b.subarray(12, 28));
  return Buffer.concat([d.update(b.subarray(28)), d.final()]).toString("utf8");
}

// Secrets pass through a private temp file, never a command line.
async function withTempFile(content, fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "mvi-"));
  const f = path.join(dir, "data.json");
  try {
    if (content !== null) fs.writeFileSync(f, content, { mode: 0o600 });
    return await fn(f);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/** pcs: [{name, host, port, user, remember, profile}], passwords: ["" | plain]. Saves passwords only where remember is on. */
async function save(pcs, passwords) {
  const b = await ensureBucket(), reg = await region();
  const needKey = pcs.some((pc, i) => pc.remember && passwords[i]);
  const key = needKey ? await settingsKey(true) : null;
  const doc = {
    version: 1,
    savedAt: new Date().toISOString(),
    savedBy: os.hostname(),
    pcs: pcs.map((pc, i) => ({
      name: pc.name, host: pc.host, port: pc.port, user: pc.user, remember: pc.remember, profile: pc.profile,
      password: pc.remember && passwords[i] ? seal(key, passwords[i]) : "",
    })),
  };
  const r = await withTempFile(JSON.stringify(doc, null, 2),
    (f) => aws(["s3api", "put-object", "--bucket", b, "--key", OBJECT, "--body", f, "--content-type", "application/json", "--region", reg]));
  if (r.code !== 0) throw new Error(explain(r.err));
  return { bucket: b, savedAt: doc.savedAt, passwords: doc.pcs.filter((p) => p.password).length };
}

/** -> {pcs, passwords, savedAt, savedBy, bucket, warning} or null when nothing was saved yet. */
async function load() {
  const b = await bucket(), reg = await region();
  const raw = await withTempFile(null, async (f) => {
    const r = await aws(["s3api", "get-object", "--bucket", b, "--key", OBJECT, f, "--region", reg]);
    if (r.code !== 0) {
      if (/NoSuchKey|NoSuchBucket|404|Not Found/i.test(r.err)) return null;
      throw new Error(explain(r.err));
    }
    return fs.readFileSync(f, "utf8");
  });
  if (raw === null) return null;
  const doc = JSON.parse(raw);
  const passwords = [], bad = [];
  let key = null;
  for (const pc of doc.pcs) {
    let pw = "";
    if (pc.password) {
      try {
        key = key || (await settingsKey(false));
        if (!key) throw new Error("the key is missing from Parameter Store");
        pw = open(key, pc.password);
      } catch {
        bad.push(pc.name);
      }
    }
    passwords.push(pw);
    delete pc.password;
  }
  return { pcs: doc.pcs, passwords, savedAt: doc.savedAt, savedBy: doc.savedBy, bucket: b,
           warning: bad.length ? `Could not decrypt the saved password for ${bad.join(", ")}. Type it again.` : "" };
}

module.exports = { save, load };
