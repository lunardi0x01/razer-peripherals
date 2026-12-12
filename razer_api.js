// Same "load under both Quickshell's JS engine and plain Node" trick as
// hue_api.js/ring_api.js: guard the one QML-only call and only assign
// module.exports when module exists.
function resolveScriptPath(fileUrl) {
  return decodeURIComponent(String(fileUrl).replace(/^file:\/\//, ""))
}

var API = typeof Qt !== "undefined"
  ? resolveScriptPath(Qt.resolvedUrl("razer_api.py").toString())
  : "razer_api.py"

function apiCmd(args) {
  var cmd = ["python3", API]
  for (var i = 0; i < args.length; i++) cmd.push(String(args[i]))
  return cmd
}

var MAX_JSON_TEXT_LENGTH = 1024 * 1024
var MAX_DEVICES = 16
var MAX_NAME_LENGTH = 200

var PID_RE = /^[0-9A-Fa-f]{1,4}$/
var HEX_COLOR_RE = /^[0-9A-Fa-f]{6}$/
var VALID_KINDS = ["keyboard", "mouse", "unknown"]
// "" is a valid connection: an unrecognized PID isn't in razer_api.py's
// device table, so there's nothing to claim about how it's attached.
var VALID_CONNECTIONS = ["wired", "wireless", ""]

// Same cap as razer_api.py's MAX_PROFILES.
var MAX_PROFILES = 5

function isValidPid(pid) {
  return PID_RE.test(String(pid))
}

function isValidHexColor(hex) {
  return HEX_COLOR_RE.test(String(hex))
}

// Device names are drawn from a fixed local table in razer_api.py, except
// for the "1532:PID" fallback for an unrecognized device -- neither is
// attacker-influenced the way a Hue bridge's room name is, but strip the
// same markup-ish characters anyway so a hand-edited settings file with
// a stray "<" can't do anything unexpected in a plain Text element.
function sanitizeName(name) {
  return String(name).replace(/[<>]/g, "").slice(0, MAX_NAME_LENGTH)
}

// Nerd Font glyphs verified present in the installed JetBrainsMono Nerd
// Font's cmap (checked directly against the font file's glyph table, the
// same verification method Hue/Ring's own docs call for -- not yet
// confirmed to visually depict the right thing once rendered, only that
// the codepoint isn't missing/tofu). "unknown" falls back to a generic
// desktop-peripheral glyph so an unrecognized device still renders
// something in the panel rather than an empty slot.
var KIND_ICONS = {
  keyboard: "", // nf-fa-keyboard
  mouse: "󰍽",   // nf-md-mouse
  unknown: ""   // nf-fa-computer
}

function deviceIcon(kind) {
  return KIND_ICONS[kind] || KIND_ICONS.unknown
}

// How a device is attached right now, for the caption next to its name.
// razer_api.py merges a model's wired and wireless PIDs into one entry and
// picks whichever interface is live, so this flips from "wireless" to
// "wired" on its own the next poll after a cable goes in.
function connectionLabel(connection) {
  return connection === "wired" || connection === "wireless" ? connection : ""
}

// "Naga V3 Pro (Profile 2)". razer_api.py only reports a profile for a
// device that has more than one, so the keyboard keeps its bare name.
// Shown because a colour save lands in the active profile only -- a mouse
// whose profile button got bumped otherwise looks like it lost its colour.
function displayName(device) {
  if (!device) return ""
  return device.profile ? device.name + " (Profile " + device.profile + ")" : device.name
}

// First device of the given kind ("keyboard"/"mouse"), or null. The bar
// widget needs a stable per-slot lookup, not just "whichever device is
// lowest" -- device array order isn't guaranteed to put the keyboard
// before the mouse.
function findByKind(devices, kind) {
  if (!Array.isArray(devices)) return null
  for (var i = 0; i < devices.length; i++) {
    if (devices[i] && devices[i].kind === kind) return devices[i]
  }
  return null
}

function parseJson(text) {
  var raw = String(text || "").trim()
  if (!raw || raw.length > MAX_JSON_TEXT_LENGTH) return null
  try {
    var parsed = JSON.parse(raw)
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null
  } catch (e) {
    return null
  }
}

function parseStatus(text) {
  var obj = parseJson(text)
  if (!obj || !Array.isArray(obj.devices)) return []
  var out = []
  for (var i = 0; i < obj.devices.length && i < MAX_DEVICES; i++) {
    var d = obj.devices[i]
    if (!d || typeof d !== "object") continue
    if (!isValidPid(d.pid)) continue
    var percent = typeof d.percent === "number" && isFinite(d.percent)
      ? Math.max(0, Math.min(100, d.percent)) : null
    var lastColor = isValidHexColor(d.lastColor) ? String(d.lastColor).toUpperCase() : ""
    var kind = VALID_KINDS.indexOf(d.kind) !== -1 ? d.kind : "unknown"
    var connection = VALID_CONNECTIONS.indexOf(d.connection) !== -1 ? d.connection : ""
    var profile = typeof d.profile === "number" && d.profile % 1 === 0 &&
      d.profile >= 1 && d.profile <= MAX_PROFILES ? d.profile : null
    out.push({
      // id is the physical peripheral (both PIDs of one model share it);
      // pid is the interface to address a set-color at. The panel keys its
      // per-device UI state by id so a pending colour survives the active
      // pid flipping when a cable is plugged in or pulled.
      id: sanitizeName(d.id || d.pid).toUpperCase(),
      pid: String(d.pid).toUpperCase(),
      name: sanitizeName(d.name || ("1532:" + d.pid)),
      kind: kind,
      connection: connection,
      // Only an explicit false hides the battery row.
      hasBattery: d.hasBattery !== false,
      percent: percent,
      charging: !!d.charging,
      lastColor: lastColor,
      responsive: !!d.responsive,
      profile: profile
    })
  }
  return out
}

function formatPercent(percent) {
  return percent === null || percent === undefined ? "—" : Math.round(percent) + "%"
}

// One device's part of the bar tooltip: "Keyboard 80%", or "Mouse wired"
// for a corded one, where a dash would read as a failed battery check.
function tooltipPart(label, device) {
  if (device && device.hasBattery === false) return label + " wired"
  return label + " " + formatPercent(device ? device.percent : null)
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    apiCmd: apiCmd,
    resolveScriptPath: resolveScriptPath,
    isValidPid: isValidPid,
    isValidHexColor: isValidHexColor,
    sanitizeName: sanitizeName,
    parseJson: parseJson,
    parseStatus: parseStatus,
    formatPercent: formatPercent,
    tooltipPart: tooltipPart,
    deviceIcon: deviceIcon,
    connectionLabel: connectionLabel,
    displayName: displayName,
    findByKind: findByKind,
    MAX_JSON_TEXT_LENGTH: MAX_JSON_TEXT_LENGTH
  }
}
