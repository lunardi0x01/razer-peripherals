const test = require("node:test")
const assert = require("node:assert/strict")
const path = require("node:path")
const RazerApi = require(path.join(__dirname, "..", "razer_api.js"))

test("apiCmd builds a python3 argv array", () => {
  const cmd = RazerApi.apiCmd(["get-status"])
  assert.equal(cmd[0], "python3")
  assert.ok(cmd[1].endsWith("razer_api.py"))
  assert.deepEqual(cmd.slice(2), ["get-status"])
})

test("apiCmd stringifies every argument", () => {
  const cmd = RazerApi.apiCmd(["set-color", "E8", 123])
  assert.deepEqual(cmd.slice(2), ["set-color", "E8", "123"])
})

test("isValidPid accepts 1-4 hex digits", () => {
  assert.equal(RazerApi.isValidPid("E8"), true)
  assert.equal(RazerApi.isValidPid("0258"), true)
  assert.equal(RazerApi.isValidPid("1"), true)
})

test("isValidPid rejects non-hex or overlong values", () => {
  assert.equal(RazerApi.isValidPid("zz"), false)
  assert.equal(RazerApi.isValidPid("12345"), false)
  assert.equal(RazerApi.isValidPid(""), false)
  assert.equal(RazerApi.isValidPid("E8; rm -rf"), false)
})

test("isValidHexColor requires exactly 6 hex digits", () => {
  assert.equal(RazerApi.isValidHexColor("0022AA"), true)
  assert.equal(RazerApi.isValidHexColor("0022aa"), true)
  assert.equal(RazerApi.isValidHexColor("#0022AA"), false)
  assert.equal(RazerApi.isValidHexColor("0022A"), false)
  assert.equal(RazerApi.isValidHexColor("0022AAFF"), false)
  assert.equal(RazerApi.isValidHexColor("GGGGGG"), false)
})

test("sanitizeName strips angle brackets and caps length", () => {
  assert.equal(RazerApi.sanitizeName("<b>Naga</b>"), "bNaga/b")
  assert.equal(RazerApi.sanitizeName("x".repeat(300)).length, 200)
})

test("parseJson rejects arrays, non-objects, and oversized text", () => {
  assert.equal(RazerApi.parseJson("[1,2,3]"), null)
  assert.equal(RazerApi.parseJson("\"just a string\""), null)
  assert.equal(RazerApi.parseJson(""), null)
  assert.equal(RazerApi.parseJson("x".repeat(RazerApi.MAX_JSON_TEXT_LENGTH + 1)), null)
})

test("parseJson accepts a plain object", () => {
  assert.deepEqual(RazerApi.parseJson('{"a":1}'), { a: 1 })
})

test("parseStatus returns [] for malformed or missing devices", () => {
  assert.deepEqual(RazerApi.parseStatus("not json"), [])
  assert.deepEqual(RazerApi.parseStatus("{}"), [])
  assert.deepEqual(RazerApi.parseStatus('{"devices":"nope"}'), [])
})

test("parseStatus parses a well-formed device list", () => {
  const text = JSON.stringify({
    devices: [
      { pid: "e8", name: "Naga V3 Pro (dongle)", percent: 87.12, charging: true,
        lastColor: "0022aa", responsive: true },
    ],
  })
  const devices = RazerApi.parseStatus(text)
  assert.equal(devices.length, 1)
  assert.equal(devices[0].pid, "E8")
  assert.equal(devices[0].percent, 87.12)
  assert.equal(devices[0].charging, true)
  assert.equal(devices[0].lastColor, "0022AA")
  assert.equal(devices[0].responsive, true)
})

test("parseStatus drops entries with an invalid pid", () => {
  const text = JSON.stringify({ devices: [{ pid: "not-hex", name: "x", percent: 50 }] })
  assert.deepEqual(RazerApi.parseStatus(text), [])
})

test("parseStatus passes through a valid kind and falls back to unknown otherwise", () => {
  const text = JSON.stringify({
    devices: [
      { pid: "E8", name: "a", kind: "mouse" },
      { pid: "B4", name: "b", kind: "keyboard" },
      { pid: "1234", name: "c", kind: "spaceship" },
      { pid: "5678", name: "d" },
    ],
  })
  const devices = RazerApi.parseStatus(text)
  assert.equal(devices[0].kind, "mouse")
  assert.equal(devices[1].kind, "keyboard")
  assert.equal(devices[2].kind, "unknown")
  assert.equal(devices[3].kind, "unknown")
})

test("parseStatus passes through a known connection and blanks an unknown one", () => {
  const text = JSON.stringify({
    devices: [
      { pid: "258", name: "BlackWidow V3 Mini", connection: "wired" },
      { pid: "B4", name: "BlackWidow V3 Mini", connection: "wireless" },
      { pid: "1234", name: "1532:1234", connection: "telepathy" },
      { pid: "5678", name: "1532:5678" },
    ],
  })
  const devices = RazerApi.parseStatus(text)
  assert.equal(devices[0].connection, "wired")
  assert.equal(devices[1].connection, "wireless")
  assert.equal(devices[2].connection, "")
  assert.equal(devices[3].connection, "")
})

test("parseStatus keeps the device id and falls back to the pid without one", () => {
  const text = JSON.stringify({
    devices: [
      { pid: "258", id: "BlackWidow V3 Mini", name: "BlackWidow V3 Mini" },
      { pid: "E8", name: "Naga V3 Pro" },
    ],
  })
  const devices = RazerApi.parseStatus(text)
  assert.equal(devices[0].id, "BLACKWIDOW V3 MINI")
  assert.equal(devices[1].id, "E8")
})

test("parseStatus keeps a real profile number and drops anything else", () => {
  const profiles = [2, 0, 6, 2.5, "2", null, undefined].map((profile) =>
    RazerApi.parseStatus(JSON.stringify({ devices: [{ pid: "E8", name: "Naga V3 Pro", profile }] }))[0].profile)
  assert.deepEqual(profiles, [2, null, null, null, null, null, null])
})

test("displayName adds the profile only when there is one", () => {
  assert.equal(RazerApi.displayName({ name: "Naga V3 Pro", profile: 1 }), "Naga V3 Pro (Profile 1)")
  assert.equal(RazerApi.displayName({ name: "BlackWidow V3 Mini", profile: null }), "BlackWidow V3 Mini")
  assert.equal(RazerApi.displayName(null), "")
})

test("connectionLabel renders only the two real connection states", () => {
  assert.equal(RazerApi.connectionLabel("wired"), "wired")
  assert.equal(RazerApi.connectionLabel("wireless"), "wireless")
  assert.equal(RazerApi.connectionLabel(""), "")
  assert.equal(RazerApi.connectionLabel("telepathy"), "")
  assert.equal(RazerApi.connectionLabel(undefined), "")
})

test("deviceIcon returns a distinct glyph per known kind and falls back for unknown", () => {
  const kbd = RazerApi.deviceIcon("keyboard")
  const mouse = RazerApi.deviceIcon("mouse")
  const unknown = RazerApi.deviceIcon("unknown")
  const bogus = RazerApi.deviceIcon("not-a-kind")
  assert.notEqual(kbd, mouse)
  assert.equal(bogus, unknown)
  assert.ok(kbd.length > 0)
  assert.ok(mouse.length > 0)
})

test("findByKind returns the first matching device or null", () => {
  const devices = [
    { pid: "B4", kind: "keyboard" },
    { pid: "E8", kind: "mouse" },
  ]
  assert.equal(RazerApi.findByKind(devices, "mouse").pid, "E8")
  assert.equal(RazerApi.findByKind(devices, "keyboard").pid, "B4")
  assert.equal(RazerApi.findByKind(devices, "unknown"), null)
  assert.equal(RazerApi.findByKind([], "mouse"), null)
  assert.equal(RazerApi.findByKind(null, "mouse"), null)
})

test("parseStatus clamps out-of-range percent and treats non-numbers as null", () => {
  const text = JSON.stringify({
    devices: [
      { pid: "E7", name: "a", percent: 150 },
      { pid: "E8", name: "b", percent: -10 },
      { pid: "B4", name: "c", percent: "full" },
    ],
  })
  const devices = RazerApi.parseStatus(text)
  assert.equal(devices[0].percent, 100)
  assert.equal(devices[1].percent, 0)
  assert.equal(devices[2].percent, null)
})

test("parseStatus drops an invalid lastColor rather than passing it through", () => {
  const text = JSON.stringify({ devices: [{ pid: "E8", name: "x", lastColor: "javascript:alert(1)" }] })
  assert.equal(RazerApi.parseStatus(text)[0].lastColor, "")
})

test("parseStatus caps the number of devices parsed", () => {
  const devices = []
  for (let i = 0; i < RazerApi.MAX_JSON_TEXT_LENGTH && devices.length < 32; i++) {
    devices.push({ pid: String(i % 16).padStart(1, "0"), name: "x", percent: 50 })
  }
  const text = JSON.stringify({ devices })
  assert.ok(RazerApi.parseStatus(text).length <= 16)
})

test("formatPercent renders a rounded percent or an em dash placeholder", () => {
  assert.equal(RazerApi.formatPercent(86.6), "87%")
  assert.equal(RazerApi.formatPercent(null), "—")
  assert.equal(RazerApi.formatPercent(undefined), "—")
})

test("a corded device has no battery, anything else is assumed to", () => {
  const parse = (extra) => RazerApi.parseStatus(JSON.stringify({ devices: [{ pid: "99", ...extra }] }))[0]
  assert.equal(parse({ hasBattery: false }).hasBattery, false)
  assert.equal(parse({}).hasBattery, true)
})

test("tooltipPart says wired instead of a dash for a corded device", () => {
  assert.equal(RazerApi.tooltipPart("Mouse", { hasBattery: false, percent: null }), "Mouse wired")
  assert.equal(RazerApi.tooltipPart("Keyboard", { hasBattery: true, percent: 80 }), "Keyboard 80%")
  assert.equal(RazerApi.tooltipPart("Mouse", null), "Mouse —")
})
