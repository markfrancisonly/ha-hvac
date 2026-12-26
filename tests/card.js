// The card's requests, on a clock the test moves. No browser:
//
//     node tests/card.js

const fs = require("fs");
const path = require("path");
const vm = require("vm");

let now = 0;
let timers = [];
let ids = 0;
const sandbox = {
  HTMLElement: class {
    attachShadow() {
      // what stays of the card: nothing is drawn in these tests, and the dialog is never opened
      this.shadowRoot = { querySelector: () => ({ addEventListener() {}, close() {}, open: false }) };
    }
    addEventListener() {} // the test hands the card its touches itself
    setPointerCapture(pointer) {
      this.captured = pointer;
    }
    hasPointerCapture(pointer) {
      return this.captured === pointer;
    }
    releasePointerCapture() {
      this.captured = null;
    }
  },
  customElements: { known: {}, get(name) { return this.known[name]; }, define(name, element) { this.known[name] = element; } },
  window: {},
  setTimeout: (run, ms) => timers.push({ id: ++ids, at: now + ms, run }) && ids,
  clearTimeout: (id) => { timers = timers.filter((timer) => timer.id !== id); },
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../custom_components/hvac/www/hvac-thermostat-card.js"), "utf8"), sandbox);

class Card extends sandbox.customElements.known["hvac-thermostat-card"] {
  _draw() {} // nothing is drawn here: what it asks of Home Assistant is what is looked at
  _face() {
    return { left: 0, top: 0, width: 320, height: 320 }; // the dial fills this square; its middle is at 160, 160
  }
}

/** A finger on the card at x, y. on: what it touches there, the setting's mark ("slider") or just the face. */
const finger = (x, y, on = "slider", pointerId = 1) => ({ pointerId, clientX: x, clientY: y, composedPath: () => [{ id: on }, {}], preventDefault() {} });

const failed = [];
const ok = (condition, text) => {
  console.log((condition ? "PASS " : "FAIL ") + text);
  if (!condition) failed.push(text);
};

/** Seconds pass: what was due runs, in order, and what those calls answer is heard. */
async function pass(seconds) {
  const until = now + seconds * 1000;
  for (;;) {
    const due = timers.filter((timer) => timer.at <= until).sort((a, b) => a.at - b.at)[0];
    if (!due) break;
    timers = timers.filter((timer) => timer !== due);
    now = due.at;
    due.run();
    await new Promise(setImmediate);
  }
  now = until;
  await new Promise(setImmediate);
}

/** A card on one thermostat. answers: what Home Assistant says to each request in turn (default: done). */
function world(state, attributes, answers = []) {
  const w = { sent: [], asked: [], pending: [] };
  w.hass = () => ({
    states: w.gone ? {} : { "climate.up": { state: w.state, attributes: { min_temp: 50, max_temp: 90, target_temp_step: 1, ...w.attributes } } },
    config: { unit_system: { temperature: "°F" } },
    localize: () => "",
    callService: (domain, service, data) => {
      w.sent.push([`${domain}.${service}`, data.entity_id, data.temperature, Object.keys(data).length]);
      w.asked.push([`${domain}.${service}`, data]);
      const answer = answers.shift();
      return answer === "held" ? new Promise((done, fail) => w.pending.push({ done, fail })) : answer === "refused" ? Promise.reject(new Error("refused")) : Promise.resolve();
    },
  });
  w.shows = (next, more = {}) => {
    w.state = next;
    w.attributes = { ...w.attributes, ...more };
    w.card.hass = w.hass();
  };
  w.state = state;
  w.attributes = attributes;
  w.card = new Card();
  w.card.setConfig({ entity: "climate.up" });
  w.card.hass = w.hass();
  w.temps = () => w.sent.map((call) => call[2]);
  return w;
}

(async () => {
  let w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(1);
  w.card._press(1);
  await pass(1.4);
  const early = [...w.sent];
  await pass(0.2);
  ok(early.length === 0 && JSON.stringify(w.sent) === JSON.stringify([["climate.set_temperature", "climate.up", 70, 2]]),
     "1 two presses of + at 68 are one request: 70, a second and a half after the last press, with a temperature and nothing else");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(1);
  w.shows("off", { temperature: null });
  await pass(5);
  const stopped = [...w.temps()];
  w.card._press(1);
  await pass(2);
  ok(stopped.length === 0 && JSON.stringify(w.temps()) === "[68]",
     "2 the thermostat is switched off before a press has gone out: nothing is sent. A press made while it is off is a new request, from the room's 67");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(1);
  w.shows("unavailable", { temperature: null, current_temperature: null });
  await pass(5);
  w.card._press(1);
  await pass(5);
  ok(w.sent.length === 0, "3 ... and the same when it drops out of reach; nothing can be asked of it then");

  w = world("off", { temperature: null, current_temperature: null });
  w.card._press(1);
  w.card._press(-1);
  await pass(5);
  w.gone = true;
  w.card.hass = w.hass();
  w.card._press(1);
  await pass(5);
  ok(w.sent.length === 0, "4 with neither a setting nor a room temperature to start from, a press asks for nothing (not for the lowest the thermostat allows)");

  w = world("heat", { temperature: 68, current_temperature: 67 }, ["held"]);
  w.card._press(1);
  await pass(2); // 69 has gone out and isn't answered yet
  w.card._press(1);
  await pass(1);
  w.pending[0].fail(new Error("refused"));
  await pass(0); // the refusal is heard before the 70 is due
  await pass(1);
  ok(JSON.stringify(w.temps()) === "[69,70]", "5 69 is refused after 70 was pressed: the 70 still goes out");

  w = world("heat", { temperature: 90, current_temperature: 67 });
  w.card._press(1);
  await pass(5);
  w.shows("heat", { temperature: 50 });
  w.card._press(-1);
  await pass(5);
  ok(w.sent.length === 0, "6 at the highest or lowest the thermostat allows, a press further asks for nothing");

  w = world("heat", { temperature: 68, current_temperature: 67 }, ["refused"]);
  w.card._press(1);
  await pass(2);
  const after = w.card._asked;
  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(2);
  const waiting = w.card._asked && w.card._asked.value;
  w.shows("heat", { temperature: 69 });
  const shown = w.card._asked;
  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(20);
  ok(after === null && waiting === 69 && shown === null && w.card._asked === null,
     "7 what was pressed is shown until the thermostat shows it; a request that is refused, or not taken up within a quarter of a minute, gives way to what the thermostat shows");

  // The dial runs from 50 at the lower left, over 70 at the top, to 90 at the lower right.
  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._dragStart(finger(150, 20));
  w.card._dragMove(finger(160, 20)); // the top of the dial
  const held = w.card._drag && w.card._drag.value;
  await pass(10);
  const meanwhile = w.sent.length;
  w.card._dragMove(finger(20, 160)); // nine o'clock
  w.card._dragEnd(finger(20, 160), true);
  await pass(1.4);
  const early2 = w.sent.length;
  await pass(0.2);
  ok(held === 70 && meanwhile === 0 && early2 === 0 && JSON.stringify(w.sent) === JSON.stringify([["climate.set_temperature", "climate.up", 57, 2]]),
     "8 the setting's mark is dragged to the top (70) and on to nine o'clock (57): nothing goes out while the finger is down, and 57 goes out once, a second and a half after it lets go");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._dragStart(finger(150, 20));
  w.card._dragMove(finger(100, 300)); // below the dial's lower left end
  const lowest = w.card._drag.value;
  w.card._dragMove(finger(220, 300)); // below its lower right end
  const highest = w.card._drag.value;
  w.card._dragMove(finger(300, 160)); // three o'clock
  w.card._dragEnd(finger(300, 160), true);
  await pass(2);
  ok(lowest === 50 && highest === 90 && JSON.stringify(w.temps()) === "[83]",
     "9 past either end of the dial the mark stops at that end: 50 and 90. Let go at three o'clock, it is 83");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._dragStart(finger(160, 20, "face"));
  w.card._dragMove(finger(20, 160, "face"));
  w.card._dragEnd(finger(20, 160, "face"), true);
  const elsewhere = w.card._drag;
  w.card._dragStart(finger(150, 20));
  w.card._dragMove(finger(20, 160));
  w.card._dragEnd(finger(20, 160), false); // the touch is taken away from the card
  w.card._dragStart(finger(128, 28));
  w.card._dragEnd(finger(128, 28), true); // touched on the mark itself (68) and let go without moving
  w.card._dragStart(finger(128, 28));
  w.card._dragMove(finger(20, 160, "slider", 2)); // another finger
  w.card._dragEnd(finger(128, 28), true);
  await pass(5);
  ok(elsewhere === null && w.sent.length === 0 && w.card._drag === null && w.card._asked === null,
     "10 nothing is set by a swipe that starts anywhere but on the mark, by a drag that is taken away, by a touch on the mark itself without a move, or by a second finger");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1);
  await pass(1);
  w.card._dragStart(finger(150, 20)); // the 69 that was pressed hasn't gone out yet
  await pass(5);
  const waiting2 = w.sent.length;
  w.card._dragMove(finger(160, 20));
  w.card._dragEnd(finger(160, 20), true);
  await pass(2);
  w.card._dragStart(finger(160, 20));
  w.card._dragMove(finger(20, 160));
  w.shows("unavailable", { temperature: null, current_temperature: null });
  w.card._dragEnd(finger(20, 160), true);
  await pass(5);
  ok(waiting2 === 0 && JSON.stringify(w.temps()) === "[70]",
     "11 a drag takes the place of a press that hasn't gone out: only where the mark is let go is sent. Let go after the thermostat dropped out of reach, nothing is");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._tap(finger(160, 24, "face")); // on the ticks at the top of the dial
  const tapped = w.card._asked && w.card._asked.value;
  await pass(1);
  w.card._tap(finger(24, 160, "face")); // and then at nine o'clock
  await pass(2);
  const taps = JSON.stringify(w.temps());
  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._tap(finger(160, 160, "face")); // the middle, on the room temperature
  w.card._tap(finger(160, 70, "face")); // inside the ring, on the numbers
  w.card._tap(finger(160, 296, "face")); // the gap at the bottom
  w.card._tap(finger(124, 262, "face")); // where the − button is
  w.card._tap(finger(92, 279, "face")); // on the ring's circle, but well past the dial's lower left end
  w.card._tap(finger(150, 20, "face")); // where the setting already is
  w.shows("unavailable", { temperature: null, current_temperature: null });
  w.card._tap(finger(160, 24, "face"));
  await pass(5);
  ok(tapped === 70 && taps === "[57]" && w.sent.length === 0,
     "12 a tap on the ring of ticks takes the setting straight there, and a second tap before it has gone out replaces it. A tap in the middle, on the numbers, in the gap at the bottom, where the setting already is, or on a thermostat out of reach sets nothing");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._dragStart(finger(160, 24)); // the finger comes down within the mark's area, on the tick for 70
  w.card._dragEnd(finger(160, 24), true);
  await pass(2);
  const beside = JSON.stringify(w.temps());
  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1); // 69, not gone out yet
  await pass(1);
  w.card._dragStart(finger(147, 50)); // within the mark's area but just inside the ring: no tick there
  w.card._dragEnd(finger(147, 50), true);
  await pass(2);
  ok(beside === "[70]" && JSON.stringify(w.temps()) === "[69]",
     "13 a tap that lands in the mark's own area, on the tick beside it, takes the setting to that tick. One that touches no tick leaves what was pressed before as it was");

  w = world("heat", { temperature: 68, current_temperature: 67, fan_modes: ["on", "off"], fan_mode: "off", automatic: true, held_mode: null });
  const was = w.card._chosen(w.hass().states["climate.up"]);
  w.card._fanFor(30);
  w.card._fanFor(0);
  w.card._modeTo("cool");
  w.shows("cool", { automatic: false, held_mode: "cool" });
  const holding = w.card._chosen(w.hass().states["climate.up"]);
  w.shows("off", { held_mode: null });
  ok(was === "auto" && holding === "cool" && w.card._chosen(w.hass().states["climate.up"]) === "off"
     && JSON.stringify(w.asked) === JSON.stringify([
       ["hvac.set_fan_timer", { entity_id: "climate.up", duration: { minutes: 30 } }],
       ["climate.set_fan_mode", { entity_id: "climate.up", fan_mode: "off" }],
       ["climate.set_hvac_mode", { entity_id: "climate.up", hvac_mode: "cool" }]]),
     "14 from the dialog: the fan for half an hour is asked of the HVAC thermostat with that time, off is the plain fan mode, and a mode is the plain mode. What shows as chosen is Auto while the house chooses, a mode while a person holds it, and Off");

  w = world("heat", { temperature: 70, current_temperature: 71, automatic: true, held_mode: null });
  w.card._press(-1); // 69, still waiting
  await pass(1);
  w.card._modeTo("heat"); // and then Heat is chosen
  await pass(3);
  ok(JSON.stringify(w.asked) === JSON.stringify([
       ["climate.set_temperature", { entity_id: "climate.up", temperature: 69 }],
       ["climate.set_hvac_mode", { entity_id: "climate.up", hvac_mode: "heat" }]]),
     "15 a temperature pressed, and a mode chosen a second later: they go out in the order they were done, the temperature first and once");

  w = world("heat", { temperature: 68, current_temperature: 67 });
  w.card._press(1); // 69
  await pass(2); // sent; the thermostat doesn't show it yet
  w.card._press(-1); // back to 68
  await pass(2);
  ok(JSON.stringify(w.temps()) === "[69,68]",
     "16 plus, and once that has gone out but isn't shown yet, minus: the 68 goes out too, though the thermostat still shows 68");

  w = world("off", { temperature: 60, current_temperature: 68 });
  w.card._press(1);
  await pass(2);
  const warmer = JSON.stringify(w.temps());
  w = world("off", { temperature: 60, current_temperature: 68 });
  w.card._press(-1);
  await pass(2);
  ok(warmer === "[69]" && JSON.stringify(w.temps()) === "[67]",
     "17 a thermostat that is off, with an old setting of 60 that it doesn't show: plus starts from the room and asks for 69, minus for 67");

  console.log(failed.length ? `${failed.length} FAILED` : "ALL PASS");
  process.exit(failed.length ? 1 : 0);
})();
