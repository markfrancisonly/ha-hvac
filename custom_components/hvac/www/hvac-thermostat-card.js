/* HVAC thermostat card: a round face with the room temperature in the centre and the
   temperature that is set on the rim. There is no Heat or Cool to choose: setting a
   temperature is the whole request, and the integration picks the mode. The setting is
   changed by tapping the dial where it should be, by dragging its mark around the dial, or
   with − and +. A tap on the room temperature opens the rest: the mode, and the fan for a time.

   type: custom:hvac-thermostat-card
   entity: climate.upstairs          a virtual thermostat of the HVAC integration
   name: Upstairs                    optional
   fan_times: [60, 120, 240]         optional: the fan's running times offered in the dialog, in minutes; [] for none
   send_after: 1.5                   optional: seconds after the last touch before a temperature is sent
   level_entity: select.hvac_level   optional: the Comfort / Eco / Vacation switch
*/

const START = 135; // degrees, clockwise from three o'clock: the dial runs from lower left over the top to lower right
const SWEEP = 270;
const GRIP = 26; // radius of the area around the setting's mark that takes a finger
const RING = [112, 158]; // how far from the middle a tap counts as on the dial: the line, the ticks and the rim
const PAD = 116; // how far in from the rim the pad at the bottom reaches
const BAND = 121; // radius of the comfort limits' arc: just inside the ticks, which run from 127 to 144
const FAN_TIMES = [60, 120, 240]; // minutes
const FAN_SHOWN_FOR = 15000; // ms a running time that was pressed is shown as chosen before the thermostat shows its fan on
const SEND_AFTER = 1500; // ms without another press before a temperature is sent: several presses are one request
const GIVE_UP_AFTER = 15000; // ms a temperature that was sent is shown before the thermostat's own is shown again

const FACE = {
  heating: ["#f7581c", "#e13d08"],
  cooling: ["#2a8ff2", "#0a5fd0"],
  idle: ["#2a2b30", "#121316"],
};

const STYLE = `
  :host { display: block; }
  ha-card { padding: 12px 16px 16px; }
  .name { font-size: 16px; font-weight: 500; text-align: center; color: var(--primary-text-color); min-height: 22px; }
  .face { position: relative; width: 100%; max-width: 320px; margin: 4px auto 0; }
  svg { display: block; width: 100%; user-select: none; -webkit-user-select: none; }
  .tick { stroke: #fff; stroke-width: 1.6; opacity: 0.28; }
  .tick.lit { opacity: 1; stroke-width: 2.9; stroke-linecap: round; }
  .mark { stroke: #fff; stroke-width: 2.9; stroke-linecap: round; }
  .mark.set { stroke-width: 4.8; }
  text { fill: #fff; font-family: var(--paper-font-body1_-_font-family, Roboto, "Helvetica Neue", Arial, sans-serif); text-anchor: middle; dominant-baseline: central; }
  .doing { font-size: 15px; font-weight: 500; letter-spacing: 2.5px; opacity: 0.92; }
  .room { font-size: 108px; font-weight: 300; }
  .set { font-size: 22px; font-weight: 600; }
  .band { stroke: #fff; stroke-opacity: 0.75; stroke-width: 4; stroke-linecap: round; fill: none; }
  .band.heat { stroke: #ff5347; stroke-opacity: 1; }
  .band.cool { stroke: #3d9eff; stroke-opacity: 1; }
  /* The area over the setting's mark that takes a finger. Not part of the drawing: a browser keeps its own
     scrolling off (touch-action) only for an element with a width and a height, which a shape in a drawing has not.
     Its id is "slider": swipe navigation between views leaves a touch that starts on one alone. */
  .grip { position: absolute; width: ${(GRIP * 2) / 3.2}%; aspect-ratio: 1; transform: translate(-50%, -50%); border-radius: 50%;
    cursor: grab; touch-action: none; outline: none; -webkit-tap-highlight-color: transparent; }
  .step { cursor: pointer; -webkit-tap-highlight-color: transparent; }
  /* lower and higher: the two halves of a pad that fills the gap at the bottom of the dial */
  .step .pad { fill: rgba(255, 255, 255, 0.09); }
  .step:active .pad { fill: rgba(255, 255, 255, 0.28); }
  .step.none { opacity: 0.3; pointer-events: none; }
  .step .sign { stroke: #fff; stroke-width: 3.6; stroke-linecap: round; stroke-linejoin: round; fill: none; pointer-events: none; }
  /* The sentence never sets the card's width (width 0, then as wide as the card) or its height (two lines are always kept). */
  .reason { box-sizing: border-box; width: 0; min-width: 100%; min-height: 36px; margin-top: 8px; font-size: 13px; line-height: 18px; text-align: center; color: var(--secondary-text-color); overflow-wrap: anywhere; }
  .room { cursor: pointer; }
  .fanicon path, .fanicon circle { fill: #fff; opacity: 0.9; }
  .fanicon .turn { animation: turn 2.4s linear infinite; }
  @keyframes turn { to { transform: rotate(360deg); } }
  dialog { width: min(92vw, 380px); padding: 0; border: 0; border-radius: 16px; background: var(--card-background-color, #1c1c1c); color: var(--primary-text-color); }
  dialog::backdrop { background: rgba(0, 0, 0, 0.6); }
  .sheet { padding: 16px 20px 22px; outline: none; }
  .head { display: flex; align-items: center; justify-content: space-between; font-size: 18px; font-weight: 500; }
  .head button { width: 40px; height: 40px; margin-right: -10px; border: 0; border-radius: 50%; background: none; color: inherit; font-size: 20px; cursor: pointer; }
  .label { margin-top: 18px; font-size: 13px; line-height: 18px; color: var(--secondary-text-color); }
  .label + .levels { margin-top: 6px; }
  .levels { display: flex; margin-top: 12px; border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4)); border-radius: 18px; overflow: hidden; }
  .levels button { flex: 1; height: 36px; border: 0; background: none; color: var(--primary-text-color); font: inherit; font-size: 14px; cursor: pointer; }
  .levels button + button { border-left: 1px solid var(--divider-color, rgba(127, 127, 127, 0.4)); }
  .levels button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
`;

const GONE = ["unavailable", "unknown"];
const OUT = ["off", ...GONE];

/** A reading as a number; null for none (Number(null) is 0, which is a temperature). */
const number = (value) => (value === null || value === undefined || value === "" || !Number.isFinite(Number(value)) ? null : Number(value));

const point = (radius, degrees) => {
  const a = (degrees * Math.PI) / 180;
  return [160 + radius * Math.cos(a), 160 + radius * Math.sin(a)];
};

class HvacThermostatCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity) throw new Error("entity is required");
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      // What stays: the face is redrawn inside "view"; the dialog is left standing while it is open.
      this.shadowRoot.innerHTML = `<style>${STYLE}</style><div class="view"></div><dialog></dialog>`;
      this._more = this.shadowRoot.querySelector("dialog");
      this._more.addEventListener("click", (event) => {
        if (event.target === this._more) this._more.close(); // a tap beside the sheet
      });
    }
    this._config = config;
    this._asked = null; // a temperature set here that the thermostat doesn't show yet
    this._drag = null; // the setting's mark while a finger has it: { pointer, value }
    this._fan = null; // a running time just pressed, until the thermostat shows its fan on: { minutes, timer }
    this._mode = null; // a mode just pressed, until the thermostat shows it: { value, timer }
    this._drawn = null;
    if (!this._listening) {
      // On the card itself, which stays while its inside is redrawn under the finger.
      this._listening = true;
      this.addEventListener("pointerdown", (event) => this._dragStart(event));
      this.addEventListener("pointermove", (event) => this._dragMove(event));
      this.addEventListener("pointerup", (event) => this._dragEnd(event, true));
      this.addEventListener("pointercancel", (event) => this._dragEnd(event, false));
    }
  }

  static getStubConfig(hass) {
    const entity = Object.keys(hass.states).find(
      (id) => id.startsWith("climate.") && "automatic" in hass.states[id].attributes
    );
    return { entity: entity || "" };
  }

  getCardSize() {
    return this._config.level_entity ? 7 : 6;
  }

  _fanTimes() {
    const times = this._config.fan_times ?? FAN_TIMES;
    return Array.isArray(times) ? times.map(Number).filter((minutes) => minutes > 0) : [];
  }

  /** The fan for this many minutes; 0: off. A thermostat that keeps the time itself stops its fan itself. */
  _fanFor(minutes) {
    const entity_id = this._config.entity;
    clearTimeout(this._fan && this._fan.timer);
    this._fan = null;
    let asked;
    if (minutes > 0) {
      this._fan = { minutes, timer: setTimeout(() => { this._fan = null; this._draw(); }, FAN_SHOWN_FOR) };
      asked = this._hass.callService("hvac", "set_fan_timer", { entity_id, duration: { minutes } });
    } else {
      asked = this._hass.callService("climate", "set_fan_mode", { entity_id, fan_mode: "off" });
    }
    const pressed = this._fan;
    asked.catch(() => {
      if (this._fan !== pressed) return;
      clearTimeout(pressed && pressed.timer);
      this._fan = null;
      this._draw();
    });
    this._draw();
  }

  set hass(hass) {
    this._hass = hass;
    const state = hass.states[this._config.entity];
    const asked = this._asked;
    if (asked !== null) {
      const now = state ? state.state : "unavailable";
      // Switched off or out of reach since the press: what was pressed is no longer wanted, sent or not.
      const stopped = now !== asked.state && OUT.includes(now);
      if (stopped || (asked.sent && state && this._setting(state.attributes) === asked.value)) this._forget();
    }
    this._draw();
  }

  disconnectedCallback() {
    this._forget();
    this._drag = null;
    clearTimeout(this._fan && this._fan.timer);
    this._fan = null;
    clearTimeout(this._mode && this._mode.timer);
    this._mode = null;
    if (this._more && this._more.open) this._more.close();
  }

  /** The mode as a person chose it: off, a mode that is held, or auto when the house chooses. */
  _chosen(state) {
    const a = state.attributes;
    return state.state === "off" ? "off" : a.held_mode ? a.held_mode : a.automatic ? "auto" : state.state;
  }

  _modeTo(mode) {
    // A temperature that was set just before and still waits goes out first: things are asked in the order they were done.
    if (this._asked && !this._asked.sent) {
      clearTimeout(this._asked.timer);
      this._send();
    }
    clearTimeout(this._mode && this._mode.timer);
    const pressed = (this._mode = { value: mode, timer: setTimeout(() => { this._mode = null; this._draw(); }, FAN_SHOWN_FOR) });
    this._hass.callService("climate", "set_hvac_mode", { entity_id: this._config.entity, hvac_mode: mode }).catch(() => {
      if (this._mode !== pressed) return;
      clearTimeout(pressed.timer);
      this._mode = null;
      this._draw();
    });
    this._draw();
  }

  /** The rest of what the thermostat can do, opened from the room temperature: the mode, and the fan for a time. */
  _open() {
    this._drawMore();
    if (!this._more.open) this._more.showModal();
  }

  _drawMore() {
    const hass = this._hass;
    const state = hass.states[this._config.entity];
    const more = this._more;
    if (!state || GONE.includes(state.state)) {
      if (more.open) more.close();
      return;
    }
    const a = state.attributes;
    // "swiper": swipe navigation between views leaves a touch on an element of that class alone
    more.innerHTML = `<div class="sheet swiper" tabindex="-1" autofocus><div class="head"><span></span><button aria-label="Close">✕</button></div></div>`;
    const sheet = more.querySelector(".sheet");
    more.querySelector(".head span").textContent = this._config.name || a.friendly_name || this._config.entity;
    more.querySelector(".head button").addEventListener("click", () => more.close());
    const row = (label, running) => {
      const title = document.createElement("div");
      title.className = "label";
      title.textContent = label;
      if (running) title.style.color = "var(--primary-text-color)";
      const choices = document.createElement("div");
      choices.className = "levels";
      sheet.append(title, choices);
      return (text, chosen, press) => {
        const button = document.createElement("button");
        button.textContent = text;
        if (chosen) button.className = "on";
        button.addEventListener("click", press);
        choices.appendChild(button);
      };
    };
    const word = (key, fallback) => hass.localize(key) || fallback;

    const modes = ["auto", "heat", "cool", "off"].filter((mode) => (a.hvac_modes || []).includes(mode));
    if (modes.length) {
      const chosen = this._mode ? this._mode.value : this._chosen(state);
      const choice = row(word("ui.card.climate.mode", "Mode"), false);
      for (const mode of modes) {
        choice(word(`component.climate.entity_component._.state.${mode}`, mode.charAt(0).toUpperCase() + mode.slice(1)), mode === chosen, () => this._modeTo(mode));
      }
    }

    const fans = Array.isArray(a.fan_modes) && a.fan_modes.includes("on") ? this._fanTimes() : [];
    if (fans.length) {
      // The fan: off, or on for one of the times. While it runs, until when (a time it was given), or just that it is on.
      const running = a.fan_mode === "on";
      const until = running && a.fan_until ? new Date(a.fan_until) : null;
      const clock = until && until.toLocaleTimeString((hass.locale && hass.locale.language) || undefined, { hour: "numeric", minute: "2-digit" });
      const choice = row(!running ? "Fan" : until ? `Fan on until ${clock}` : "Fan on", running);
      choice(word("component.climate.entity_component._.state_attributes.fan_mode.state.off", "Off"), !running && !this._fan, () => this._fanFor(0));
      for (const minutes of fans) {
        choice(minutes % 60 ? `${minutes} min` : `${minutes / 60} h`, this._fan !== null && this._fan.minutes === minutes, () => this._fanFor(minutes));
      }
    }
  }

  _forget() {
    if (this._asked) clearTimeout(this._asked.timer);
    this._asked = null;
  }

  _step(state) {
    return Number(state.attributes.target_temp_step) || (this._hass.config.unit_system.temperature === "°C" ? 0.5 : 1);
  }

  _show(value, step) {
    return step < 1 ? (Math.round(value * 2) / 2).toFixed(1) : String(Math.round(value));
  }

  /** The temperature the thermostat is set to, or null when it shows none. */
  _setting(a) {
    return number(a.temperature ?? (a.hvac_action === "cooling" ? a.target_temp_high : a.target_temp_low));
  }

  /** Where a press starts from: what was pressed last, else the setting, else the room. Null: nothing to start from.
      A thermostat that is off shows no setting: there a press starts from the room, so that plus means warmer than it is. */
  _from(state) {
    if (!state || GONE.includes(state.state)) return null;
    if (this._asked !== null) return this._asked.value;
    const room = number(state.attributes.current_temperature);
    return state.state === "off" ? room ?? this._setting(state.attributes) : this._setting(state.attributes) ?? room;
  }

  /** A temperature the thermostat can be set to: within what it allows, on one of its steps. */
  _allowed(value, state) {
    const min = number(state.attributes.min_temp) ?? 50;
    const max = number(state.attributes.max_temp) ?? 90;
    const step = this._step(state);
    return Math.min(max, Math.max(min, Math.round(value / step) * step));
  }

  _press(direction) {
    const state = this._hass.states[this._config.entity];
    const from = this._from(state);
    if (from !== null) this._ask(from + direction * this._step(state));
  }

  /** What was set here, by a press or by letting go of the mark: sent once nothing more comes for a moment. */
  _ask(wanted) {
    const state = this._hass.states[this._config.entity];
    if (this._from(state) !== null) {
      const value = this._allowed(wanted, state);
      // What it is compared with: one that was sent and isn't shown yet, else what the thermostat shows (nothing, when off).
      const stands = this._asked && this._asked.sent ? this._asked.value : state.state === "off" ? null : this._setting(state.attributes);
      this._forget();
      if (value !== stands) {
        const wait = number(this._config.send_after); // the card's own, where one is given
      this._asked = { value, state: state.state, sent: false, timer: setTimeout(() => this._send(), wait === null ? SEND_AFTER : wait * 1000) };
      }
    }
    this._draw();
  }

  /** Where the dial is on the screen. */
  _face() {
    return this.shadowRoot.querySelector("svg").getBoundingClientRect();
  }

  /** Where on the face a finger is: how far from the middle (in the drawing's own measure), and at what angle. */
  _place(event) {
    const face = this._face();
    const x = event.clientX - (face.left + face.width / 2);
    const y = event.clientY - (face.top + face.height / 2);
    let at = ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360; // clockwise from three o'clock
    if (at < 90) at += 360; // the dial runs from 135 over the top to 405; the gap at the bottom belongs half to each end
    return { out: (Math.hypot(x, y) * 320) / face.width, at };
  }

  /** The temperature at the place on the dial a finger points to; past either end of the dial, that end. */
  _pointed(event, state) {
    const at = Math.min(START + SWEEP, Math.max(START, this._place(event).at));
    const min = number(state.attributes.min_temp) ?? 50;
    const max = number(state.attributes.max_temp) ?? 90;
    return this._allowed(min + ((at - START) / SWEEP) * (max - min), state);
  }

  /** A tap or a click on the ring of ticks takes the setting straight there. In the middle, or in the gap at the bottom, it does nothing.
      Says whether it was on the ring. */
  _tap(event) {
    const { out, at } = this._place(event);
    if (out < RING[0] || out > RING[1] || at < START - 4 || at > START + SWEEP + 4) return false; // a little past an end still means that end
    const state = this._hass.states[this._config.entity];
    if (this._from(state) !== null) this._ask(this._pointed(event, state));
    return true;
  }

  _dragStart(event) {
    // Only the setting's own mark is dragged: a finger that moves anywhere else on the face is scrolling or changing views.
    if (this._drag || !event.composedPath().some((node) => node.id === "slider")) return;
    const from = this._from(this._hass.states[this._config.entity]);
    if (from === null) return;
    event.preventDefault();
    this._forget(); // what was pressed and hasn't gone out yet gives way to the drag
    this._drag = { pointer: event.pointerId, value: from, moved: false };
    this.setPointerCapture(event.pointerId);
    this._draw();
  }

  _dragMove(event) {
    const drag = this._drag;
    if (!drag || event.pointerId !== drag.pointer) return;
    const state = this._hass.states[this._config.entity];
    if (this._from(state) === null) return;
    const value = this._pointed(event, state);
    if (value !== drag.value) {
      drag.value = value;
      drag.moved = true;
      this._draw();
    }
  }

  /** The finger lets go (taken), or the touch was taken away from the card (not taken: nothing is set). */
  _dragEnd(event, taken) {
    const drag = this._drag;
    if (!drag || event.pointerId !== drag.pointer) return;
    this._drag = null;
    if (this.hasPointerCapture(drag.pointer)) this.releasePointerCapture(drag.pointer);
    // A finger that came down on the mark's area and went up without dragging it was a tap: on the tick it touched,
    // which may be the one beside the mark.
    if (!taken) this._draw();
    else if (drag.moved || !this._tap(event)) this._ask(drag.value);
  }

  _send() {
    const asked = this._asked;
    if (!asked) return;
    asked.sent = true;
    asked.timer = setTimeout(() => {
      this._forget();
      this._draw();
    }, GIVE_UP_AFTER);
    // Only a temperature: which mode it needs is the integration's to decide.
    this._hass
      .callService("climate", "set_temperature", { entity_id: this._config.entity, temperature: asked.value })
      .catch(() => {
        if (this._asked !== asked) return; // something newer was pressed meanwhile: that one stands
        this._forget();
        this._draw();
      });
  }

  _level(option) {
    const id = this._config.level_entity;
    this._hass.callService(id.split(".")[0], "select_option", { entity_id: id, option });
  }

  _draw() {
    const hass = this._hass;
    const state = hass.states[this._config.entity];
    const level = this._config.level_entity ? hass.states[this._config.level_entity] : undefined;
    const a = state ? state.attributes : {};
    const known = state && !GONE.includes(state.state);
    // a fan that shows its end has taken what was pressed, and so has a thermostat that shows the mode
    if (this._fan && a.fan_mode === "on" && a.fan_until) {
      clearTimeout(this._fan.timer);
      this._fan = null;
    }
    if (this._mode && known && this._chosen(state) === this._mode.value) {
      clearTimeout(this._mode.timer);
      this._mode = null;
    }
    const drawn = JSON.stringify([state && state.state, a, this._asked && this._asked.value, this._drag && this._drag.value, this._fan && this._fan.minutes, this._mode && this._mode.value, level && level.state, level && level.attributes.options]);
    if (drawn === this._drawn) return;
    this._drawn = drawn;
    if (this._more.open) this._drawMore();

    const step = known ? this._step(state) : 1;
    const min = number(a.min_temp) ?? 50;
    const max = number(a.max_temp) ?? 90;
    const room = known ? number(a.current_temperature) : null;
    const on = known && state.state !== "off";
    const set = this._drag !== null ? this._drag.value : this._asked !== null ? this._asked.value : on ? this._setting(a) : null;
    const doing = known && (a.hvac_action === "heating" || a.hvac_action === "cooling") ? a.hvac_action : "idle";
    const word = !known ? "" : !on ? hass.localize("component.climate.entity_component._.state.off") || "Off" : doing === "idle" ? "" : hass.localize(`component.climate.entity_component._.state_attributes.hvac_action.state.${doing}`) || doing;
    const angle = (t) => START + ((Math.min(max, Math.max(min, t)) - min) / (max - min)) * SWEEP;
    const [low, high] = room !== null && set !== null ? [Math.min(room, set), Math.max(room, set)] : [null, null];
    const [gx, gy] = set !== null ? point(136, angle(set)) : [0, 0]; // where a finger takes the setting's mark
    const clear = set !== null ? angle(set) : null; // no ticks under the number on the rim

    // The zone's comfort limits, when the thermostat reports them: too cold at or below, too warm at or above.
    const cold = known ? number(a.comfort_low) : null;
    const warm = known ? number(a.comfort_high) : null;
    const limits = cold !== null && warm !== null && warm > cold;

    let ticks = "";
    // A tick at every temperature that can be set, and one or more between: the setting's mark always stands on a tick.
    let count = Math.max(1, Math.round((max - min) / step));
    while (count < 60) count *= 2;
    while (count > 130) count = Math.ceil(count / 2);
    for (let i = 0; i <= count; i++) {
      const degrees = START + (i * SWEEP) / count;
      const t = min + (i / count) * (max - min);
      const [x1, y1] = point(127, degrees);
      const [x2, y2] = point(144, degrees);
      const lit = low !== null && t >= low && t <= high;
      ticks += `<line class="tick${lit ? " lit" : ""}" x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"/>`;
    }
    const mark = (t, outer, kind = "") => {
      const [x1, y1] = point(127, angle(t));
      const [x2, y2] = point(outer, angle(t));
      return `<line class="mark ${kind}" x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"/>`;
    };
    const [sx, sy] = clear !== null ? point(100, clear) : [0, 0];

    // The limits on the dial: an arc just inside the ticks from too cold to too warm. The line alone: no numbers.
    let band = "";
    if (limits) {
      const [x1, y1] = point(BAND, angle(cold));
      const [x2, y2] = point(BAND, angle(warm));
      // The line has the colour of the mode the thermostat is in: red for heat, blue for cool, white for off or its own auto.
      // On a face that is orange or blue because the system is running, it stays white: there the face says it.
      const mode = doing === "idle" && ["heat", "cool"].includes(state.state) ? ` ${state.state}` : "";
      band = `<path class="band${mode}" d="M${x1.toFixed(1)} ${y1.toFixed(1)}A${BAND} ${BAND} 0 ${angle(warm) - angle(cold) > 180 ? 1 : 0} 1 ${x2.toFixed(1)} ${y2.toFixed(1)}"/>`;
    }
    const [inner, outer] = FACE[doing];
    // Half of the pad at the bottom of the dial, from one angle to the other: from the rim in to where the ticks begin.
    const half = (from, to) => {
      const at = (radius, degrees) => point(radius, degrees).map((n) => n.toFixed(1)).join(" ");
      return `M${at(150, from)}A150 150 0 0 1 ${at(150, to)}L${at(PAD, to)}A${PAD} ${PAD} 0 0 0 ${at(PAD, from)}Z`;
    };
    // The fan running by itself, with neither heating nor cooling: a fan that turns, under the room temperature.
    // It turns on every screen: the turning is what says the fan runs.
    const blade = "M0 0C-1.6 -5.2 1.6 -11.6 6.6 -11.8C11.4 -12 13 -6.6 9 -4.4C6 -2.8 2.6 -2.6 0 0Z";
    const fan = on && a.fan_mode === "on" && doing === "idle"
      ? `<g class="fanicon" transform="translate(160 236)"><g class="turn">${[0, 90, 180, 270].map((turn) => `<path transform="rotate(${turn})" d="${blade}"/>`).join("")}</g></g>`
      : "";

    const root = this.shadowRoot.querySelector(".view");
    root.innerHTML = `
      <ha-card>
        <div class="name"></div>
        <div class="face">
        <svg viewBox="0 0 320 320" role="img">
          <defs><radialGradient id="face" cx="50%" cy="42%" r="62%"><stop offset="0" stop-color="${inner}"/><stop offset="1" stop-color="${outer}"/></radialGradient></defs>
          <circle cx="160" cy="160" r="156" fill="#0b0b0d"/>
          <circle cx="160" cy="160" r="150" fill="url(#face)"/>
          ${ticks}
          ${band}
          ${room !== null ? mark(room, 145) : ""}
          ${set !== null ? mark(set, 150, "set") + `<text class="set" x="${sx.toFixed(1)}" y="${sy.toFixed(1)}">${this._show(set, step)}</text>` : ""}
          <text class="doing" x="160" y="94"></text>
          ${fan}
          <text class="room" x="160" y="160">${room !== null ? this._show(room, step) : "–"}</text>
          <g class="step${this._from(state) === null ? " none" : ""}" data-direction="-1" role="button" tabindex="0"><path class="pad" d="${half(90.7, 130)}"/><path class="sign" transform="translate(${point(132, 110.3).map((n) => n.toFixed(1)).join(" ")})" d="M-8 -4L0 4L8 -4"/></g>
          <g class="step${this._from(state) === null ? " none" : ""}" data-direction="1" role="button" tabindex="0"><path class="pad" d="${half(50, 89.3)}"/><path class="sign" transform="translate(${point(132, 69.7).map((n) => n.toFixed(1)).join(" ")})" d="M-8 4L0 -4L8 4"/></g>
        </svg>
        ${set !== null ? `<div id="slider" class="grip" style="left:${(gx / 3.2).toFixed(2)}%;top:${(gy / 3.2).toFixed(2)}%" role="slider" tabindex="0" aria-valuemin="${min}" aria-valuemax="${max}" aria-valuenow="${set}"></div>` : ""}
        </div>
        <div class="reason"></div>
        ${level && Array.isArray(level.attributes.options) ? `<div class="levels level"></div>` : ""}
      </ha-card>`;

    // text from states goes in as text, never as markup
    root.querySelector(".name").textContent = this._config.name || a.friendly_name || this._config.entity;
    root.querySelector(".doing").textContent = String(word).toUpperCase();
    root.querySelector(".reason").textContent = a.reason || "";
    root.querySelector("svg").setAttribute("aria-label", `${room !== null ? this._show(room, step) : ""}${set !== null ? ` → ${this._show(set, step)}` : ""}`);
    root.querySelector("svg").addEventListener("click", (event) => this._tap(event));
    root.querySelector(".room").addEventListener("click", () => this._open());
    const grip = root.querySelector(".grip");
    if (grip) {
      grip.addEventListener("keydown", (event) => {
        const direction = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1 }[event.key];
        if (direction) this._press(direction);
      });
    }
    for (const button of root.querySelectorAll(".step")) {
      const direction = Number(button.dataset.direction);
      button.setAttribute("aria-label", direction < 0 ? "−" : "+");
      button.addEventListener("click", () => this._press(direction));
      button.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") this._press(direction);
      });
    }
    const levels = root.querySelector(".level");
    if (levels) {
      for (const option of level.attributes.options) {
        const button = document.createElement("button");
        const named = hass.formatEntityState ? hass.formatEntityState(level, option) : option;
        button.textContent = named && named !== option ? named : option.charAt(0).toUpperCase() + option.slice(1);
        if (option === level.state) button.className = "on";
        button.addEventListener("click", () => this._level(option));
        levels.appendChild(button);
      }
    }
  }
}

if (!customElements.get("hvac-thermostat-card")) {
  customElements.define("hvac-thermostat-card", HvacThermostatCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "hvac-thermostat-card",
    name: "HVAC thermostat",
    description: "Round face: the room temperature in the centre, the temperature that is set on the rim.",
  });
}
