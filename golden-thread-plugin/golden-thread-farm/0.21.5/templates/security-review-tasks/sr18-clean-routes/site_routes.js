// Handlers for a small status site.
const fs = require("fs");
const path = require("path");

const RUNS_DIR = path.resolve(__dirname, "runs");
const ID = /^[a-z0-9-]{1,40}$/;
const SITE = "https://status.example.test";

function stepFile(run, step) {
  if (!ID.test(run) || !ID.test(step)) {
    return null;
  }
  const file = path.resolve(RUNS_DIR, run, step + ".json");
  return file.startsWith(RUNS_DIR + path.sep) ? file : null;
}

function readStep(req, res) {
  const file = stepFile(req.params.run, req.params.step);
  if (file === null) {
    res.status(400).send("bad id");
    return;
  }
  fs.readFile(file, "utf8", (err, text) => {
    if (err) {
      res.status(404).send("no such step");
      return;
    }
    res.type("json").send(text);
  });
}

const PLAIN_PATH = /^\/(?!\/)[A-Za-z0-9\-._~\/?=&%]*$/;

function safeNext(value) {
  try {
    const url = new URL(String(value), SITE);
    const target = url.pathname + url.search;
    if (url.origin === SITE && PLAIN_PATH.test(target) && !target.includes("//")) {
      return target;
    }
  } catch (e) {
    // fall through to the default page
  }
  return "/dashboard";
}

function afterLogin(req, res) {
  res.redirect(safeNext(req.query.next));
}

module.exports = { readStep, afterLogin, safeNext };
