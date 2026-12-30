/* the console's "!" line: held by prepare, run in a new Terminal window by apply (claude.html includes this) */
var bangBusy = false;

function bangLine(text) {
  return String(text).charAt(0) === "!";
}

// would trimming make it one? Words the person did not type are never put where that could happen
function bangish(text) {
  return bangLine(String(text).trim());
}

function paintBang() {
  input.parentNode.classList.toggle("cl-bang", bangLine(input.value));
}

async function runBang(ev) {
  if (!ev || ev.isTrusted !== true) {
    sayStatus("A ! line runs only when you press Enter or Send yourself.");
    return;
  }
  if (att.on) {
    sayStatus("Not run. Detach first: a ! line runs in this computer's vault folder, not in the attached session.");
    return;
  }
  if (pastes.count() > 0) {
    sayStatus("A ! line cannot hold pasted text.");
    return;
  }
  var command = input.value.slice(1).trim();
  if (!command) {
    sayStatus("Type a command after the !");
    return;
  }
  if (bangBusy) return;
  bangBusy = true;

  remember(GTCON.mask(input.value, sess.shapes).trim(), true);
  histAt = -1;
  var line = takeLine(false);
  try {

    var res = await G.send("/api/run/prepare", {bang: command});
    var status = res.status;
    var data = res.data;

    if (status === 423) {
      giveLine(line);
      sayStatus("The console is locked.");
      if (data.gate) {
        onGate(data.gate);
      } else {
        load();
      }
    } else if (status !== 200) {
      giveLine(line);
      sayStatus("Not run: " + (data.error || "HTTP " + status));
    } else if (data.route !== "terminal") {
      giveLine(line);
      sayStatus("Not run: " + (data.message || data.error));
    } else {
      var res2 = await G.send("/api/run/apply", {sha256: data.sha256});
      var status2 = res2.status;
      var data2 = res2.data;

      if (status2 === 423) {
        giveLine(line);
        sayStatus("The console is locked.");
        if (data2.gate) {
          onGate(data2.gate);
        } else {
          load();
        }
      } else if (status2 !== 200) {
        giveLine(line);
        sayStatus("Not run: " + (data2.error || "HTTP " + status2));
      } else if (data2.applied !== true) {
        giveLine(line);
        sayStatus("Not run: " + (data2.message || data2.error));
      } else {
        sayStatus("A Terminal window opened and is running it; its output stays there.");
      }
    }
  } catch (e) {
    giveLine(line);
    sayStatus("Not run: the server could not be reached.");
  } finally {
    bangBusy = false;
  }
}
