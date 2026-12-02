// Shared AntD Select option picking for browser acceptance scripts (S41 T7).
//
// AntD renders a Select's options in a virtual list: only about ten options exist in the
// DOM, and the list holder clips them (overflow hidden, scrolled by its own wheel handler).
// Clicking an option by locator alone therefore fails in two ways: an option outside the
// rendered window never appears (30s wait), and an option that is rendered but clipped makes
// Playwright scroll the holder itself while the list re-renders, so the node moves or is
// replaced under the pending click ("outside of the viewport", "not stable", "detached").
// The helpers below bring the option fully into the list's visible area with real wheel
// input, wait until the list stops moving, and only then click once. No click is retried.

const MAX_STEPS = 200;

// Wait until an element has no running animations and keeps the same position for
// consecutive frames, so a click lands where the element finally rests.
export async function settle(locator, what) {
  const still = await locator.evaluate(async (element) => {
    await Promise.all(element.getAnimations({ subtree: true }).map((a) => a.finished.catch(() => undefined)));
    const frame = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    let last = JSON.stringify(element.getBoundingClientRect());
    for (let i = 0; i < 30; i += 1) {
      await frame();
      const now = JSON.stringify(element.getBoundingClientRect());
      if (now === last) return true;
      last = now;
    }
    return false;
  });
  if (!still) throw new Error(`${what} kept moving and never settled`);
}

// Diagnostics only (cloud run 46840738657: "no option list", cause unknown). Records focus,
// mouse and popup class changes while a pick is in progress; never changes the page or a verdict.
export async function watchSelects(page) {
  await page.evaluate(() => {
    window.nschedSelectWatch?.stop();
    const events = [];
    const name = (e) => (e?.tagName ? `${e.tagName.toLowerCase()}.${String(e.className?.baseVal ?? e.className).slice(0, 60)}` : "document");
    const add = (what, e) => { events.push(`${Math.round(performance.now())} ${what} ${name(e)}`); if (events.length > 40) events.shift(); };
    const types = ["focusin", "focusout", "mousedown", "mouseup", "click", "scroll"];
    const listener = (event) => add(event.type, event.target);
    for (const type of types) document.addEventListener(type, listener, { capture: true, passive: true });
    const observer = new MutationObserver((records) => {
      for (const { target } of records) {
        if (target.classList?.contains("ant-select-dropdown")) {
          events.push(`${Math.round(performance.now())} popup ${target.className}`);
          if (events.length > 40) events.shift();
        }
      }
    });
    observer.observe(document.body, { subtree: true, attributes: true, attributeFilter: ["class"] });
    window.nschedSelectWatch = {
      events,
      stop: () => {
        for (const type of types) document.removeEventListener(type, listener, { capture: true });
        observer.disconnect();
        delete window.nschedSelectWatch;
      },
    };
  });
  return () => page.evaluate(() => window.nschedSelectWatch?.stop()).catch(() => undefined);
}

// The scene at the moment of a failure, as one line for the CI log.
const scene = (page) => page.evaluate(() => JSON.stringify({
  now: Math.round(performance.now()),
  hash: window.location.hash,
  popups: [...document.querySelectorAll(".ant-select-dropdown")].map((e) => ({
    class: e.className,
    height: Math.round(e.getBoundingClientRect().height),
    list: Boolean(e.querySelector(".ant-select-dropdown-list-holder")),
    text: e.textContent.slice(0, 40),
  })),
  focus: document.activeElement?.outerHTML.slice(0, 160) ?? "",
  modals: [...document.querySelectorAll(".ant-modal-wrap")].filter((e) => e.getBoundingClientRect().height > 0).length,
  events: window.nschedSelectWatch?.events ?? [],
})).catch((error) => `scene unavailable: ${error.message}`);

// The open dropdown that belongs to this select field (not whichever popup is visible).
export async function dropdownOf(page, field) {
  const listId = await field.evaluate((element) =>
    element.getAttribute("aria-controls") ?? element.querySelector("[aria-controls]")?.getAttribute("aria-controls"));
  const dropdown = listId
    ? page.locator(".ant-select-dropdown:visible", { has: page.locator(`[id="${listId}"]`) })
    : page.locator(".ant-select-dropdown:visible").last();
  await dropdown.waitFor();
  await settle(dropdown, "select dropdown");
  return dropdown;
}

// The holder's scroll offset, range and the rendered options' positions; stable once the
// virtual list has applied a wheel step and re-rendered.
const listState = (holder) => holder.evaluate((element) => ({
  top: element.scrollTop,
  max: element.scrollHeight - element.clientHeight,
  rendered: [...element.querySelectorAll(".ant-select-item-option")]
    .map((option) => `${option.textContent}@${option.getBoundingClientRect().top}`).join("|"),
}));

async function steadyList(holder, what) {
  let last = JSON.stringify(await listState(holder));
  for (let i = 0; i < 30; i += 1) {
    await holder.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const now = JSON.stringify(await listState(holder));
    if (now === last) return JSON.parse(now);
    last = now;
  }
  throw new Error(`${what} list kept moving and never settled`);
}

// Bring the option fully inside the open dropdown's visible list area and return it.
export async function revealOption(page, dropdown, optionText) {
  const what = `select option “${optionText}”`;
  const option = dropdown.locator(".ant-select-item-option", { hasText: optionText }).first();
  const holder = dropdown.locator(".ant-select-dropdown-list-holder").first();
  if ((await holder.count()) === 0) {
    // AntD always renders the holder; without it, the dropdown is empty or not a Select list.
    throw new Error(`${what}: the dropdown has no option list; ${await scene(page)}`);
  }
  const box = await holder.boundingBox();
  if (!box) throw new Error(`${what}: the option list is not visible`);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  const wheel = async (dy) => {
    await page.mouse.wheel(0, dy);
    return steadyList(holder, what);
  };
  // Where the option is relative to the list's visible area, or null when not rendered.
  // Measured live: a multiple select's dropdown moves when its tags change height.
  const placement = async () => {
    if ((await option.count()) === 0) return null;
    return option.evaluate((element) => {
      const rect = element.getBoundingClientRect();
      const list = element.closest(".ant-select-dropdown-list-holder").getBoundingClientRect();
      return { above: list.top - rect.top, below: rect.bottom - list.bottom };
    });
  };

  let state = await steadyList(holder, what);
  let place = await placement();
  if (place === null && state.top > 0) {
    // Not in the rendered window around the current selection: start from the top.
    for (let step = 0; step < MAX_STEPS && state.top > 0; step += 1) state = await wheel(-state.top);
    place = await placement();
  }
  for (let step = 0; step < MAX_STEPS && place === null; step += 1) {
    const room = state.max - state.top;
    if (room <= 0) throw new Error(`${what} is not in the list`);
    state = await wheel(Math.min(room, Math.max(box.height - 32, 32)));
    place = await placement();
  }
  if (place === null) throw new Error(`${what} was not reached within ${MAX_STEPS} list steps`);
  // Rendered but clipped at an edge: move the list by exactly the clipped amount.
  for (let step = 0; step < MAX_STEPS && (place.above > 0.5 || place.below > 0.5); step += 1) {
    const before = state;
    state = await wheel(place.above > 0.5 ? -Math.ceil(place.above) : Math.ceil(place.below));
    place = await placement();
    if (place === null) throw new Error(`${what} left the rendered list while being scrolled into view`);
    if (state.top === before.top && (place.above > 0.5 || place.below > 0.5)) {
      throw new Error(`${what} stays clipped but the list no longer scrolls `
        + `(scrollTop ${state.top}/${state.max}, clipped above ${place.above}px, below ${place.below}px)`);
    }
  }
  if (place.above > 0.5 || place.below > 0.5) throw new Error(`${what} could not be scrolled fully into the list`);
  await settle(option, what);
  return option;
}

// Choose an option in a single-select AntD Select and wait until the dropdown closes.
// `select` is a CSS class selector (first visible match) or a locator for the field.
export async function chooseOption(page, select, optionText) {
  const field = typeof select === "string" ? page.locator(`${select}:visible`).first() : select;
  await field.waitFor();
  if ((await field.innerText()).trim() === optionText) return;
  // Centre the field so the popup has room on either side and needs no page scrolling.
  await field.evaluate((element) => element.scrollIntoView({ block: "center", inline: "nearest" }));
  await settle(field, "select field");
  const stopWatching = await watchSelects(page);
  try {
    await field.click();
    const dropdown = await dropdownOf(page, field);
    const option = await revealOption(page, dropdown, optionText);
    await option.click();
    // A single select closes once the click registered; one click, then the shown state.
    await dropdown.waitFor({ state: "hidden", timeout: 3000 }).catch(async () => {
      throw new Error(`select option “${optionText}” was clicked but the dropdown stayed open; ${await scene(page)}`);
    });
  } finally {
    await stopWatching();
  }
}
