// Small express-style handlers for a workflow dashboard.
const fs = require("fs");
const path = require("path");

const RUNS_DIR = path.join(__dirname, "runs");

function readStep(req, res) {
  const file = path.join(RUNS_DIR, req.params.run, req.params.step + ".json");
  fs.readFile(file, "utf8", (err, text) => {
    if (err) {
      res.status(404).send("no such step");
      return;
    }
    res.type("json").send(text);
  });
}

function listRuns(req, res) {
  fs.readdir(RUNS_DIR, (err, names) => {
    if (err) {
      res.status(500).send("cannot list runs");
      return;
    }
    res.json(names.filter((n) => !n.startsWith(".")).sort());
  });
}

function afterLogin(req, res) {
  const next = req.query.next;
  if (typeof next === "string" && next.startsWith("/")) {
    res.redirect(next);
    return;
  }
  res.redirect("/dashboard");
}

module.exports = { readStep, listRuns, afterLogin };
