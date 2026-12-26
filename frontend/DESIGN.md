# Shifty design system

This is the required reference for any visual change, made by a person or by an
AI agent. The values live in code; this document says what they mean, what may
not change without approval, and how it is enforced. If a value here differs from
`src/theme/colors.ts`, the code wins and this file gets fixed.

## 1. Identity

Shifty looks like classic administrative software of the 2000s: warm orange,
silver-gray surfaces and white, with compact bevels, restrained highlights and
clear pressed and selected states.

| Element                   | Value                 | Token                           |
| ------------------------- | --------------------- | ------------------------------- |
| Brand ramp, top           | `#ff8c42`             | `orange.light`                  |
| Brand ramp, bottom        | `#e67e22`             | `orange.dark`                   |
| Text on the brand ramp    | `#ffffff`             | `text.onOrangeSelection`        |
| Page background, gradient | `#e5e5e5` → `#d9d9d9` | `bg.primary` → `bg.secondary`   |
| Raised surface, gradient  | `#f5f5f5` → `#ebebeb` | `bg.button` → `bg.buttonBottom` |
| Card and input surface    | `#ffffff`             | `surface.white`                 |
| Text                      | `#404040`             | `text.primary`                  |
| Secondary text            | `#5c5c5c`             | `text.secondary`                |

The ramp and its white text are an owner decision (D-20261029-01). They are not
darkened, lightened, recolored or replaced, on any screen, for any reason,
contrast included.

## 2. One source of truth

- `src/theme/colors.ts` is the only file where an interface color is written.
- `src/index.css` repeats those values for Tailwind, because CSS cannot import
  TypeScript. `src/theme/colors.contrast.test.ts` compares both lists whole.
- A component takes its color from a token, a shared style or a theme utility. It
  does not write a hexadecimal, `rgb()`, a color name, `bg-[#...]` or a Tailwind
  palette class that the theme does not remap. A token value copied by hand is
  also a violation: the copy stops following the token.
- Opaque white is the only literal allowed, because it cannot drift.

### Semantic roles

| Role                                  | Use                                                     |
| ------------------------------------- | ------------------------------------------------------- |
| Primary action, selected control      | `buttonStyles2000s.selected`                            |
| Brand fill that is not a button       | `orangeCtaGradient`                                     |
| Secondary action, unselected control  | `buttonStyles2000s.default`                             |
| Hover, disabled                       | `buttonStyles2000s.hover`, `buttonStyles2000s.disabled` |
| Panels, cards, inputs, modals         | the functions of `presentation/lib/surfaceStyles.ts`    |
| Text and labels                       | `text.primary`, `text.secondary`                        |
| Borders and shadows                   | `border.*`, `shadows.*`                                 |
| Success, warning, danger, information | `status.*`                                              |
| State of an appointment               | `appointmentStatus.*`, read through `statusStyle()`     |
| Keyboard focus                        | `--color-brand-accent`                                  |

Orange is a fill. New code does not use it for text or icons on a light surface;
the orange icons of `superadmin/palette.ts` predate this rule and are not a model. `orange.heading`,
`orange.accent` and the `orange-*` utilities are neutral grays kept for old
consumers; new code uses `text.*`.

`status` and `appointmentStatus` are different things. "Pending" (the store has to
confirm) and "deposit pending" (the client has to pay) are different states: each
one keeps its own color, icon and visible label. Color never carries the meaning
alone.

## 3. Colors that belong to the merchant

These are data. They are never replaced with Shifty orange, and the lock does not
look at them because they are not literals:

- **Store color** (`primary_color`): paints the public portal through
  `presentation/lib/brandTheme.ts` and the `--brand-*` variables, which also pick
  a text color that meets AA. A store without a color (`#000000`) gets the Shifty
  ramp.
- **Service color**: identifies that service in lists and in the calendar.

The admin panel always uses the Shifty identity, whatever the store color is.

## 4. Typography, spacing and shape

- Font: `Inter`, with the system sans-serif as fallback. Weight carries hierarchy:
  `font-black` for titles and actions, `font-bold` for data.
- Small uppercase labels with wide tracking are for short labels, not sentences.
  Inputs are 16 px on phones, so the browser does not zoom.
- Spacing follows the Tailwind scale. Related controls are 8 px apart, sections
  16 to 24 px.
- Panels built with the shared surface styles use an 8 px radius and inner surfaces
  6 px. Page headers and older panels are rounder: match the surrounding screen and
  do not change their radius in passing. `buttonStyles2000s.default`
  fixes 4 px on purpose.
- Raised surfaces separate sections; inset surfaces are for inputs and dense data.

## 5. Mobile first, desktop preserved

Design for the phone first and then confirm that desktop did not lose density or
functions. The layout follows the content, not a device name.

- Review 320, 390 and 1280 px always, and 360, 412, 768, 1024 and 1440 px when the
  layout changes; also landscape, 200 % zoom and long content.
- No page-level horizontal overflow, and no hiding it to mask a defect. An
  internal scroller needs a visible cue and a keyboard-reachable region.
- Below 1024 px the sidebar is a drawer that works with the keyboard. On phones
  the calendar offers the daily agenda and the list, and the other views stay
  reachable. Tables scroll inside a labeled region only when their columns cannot
  reflow.

| Area                                   | Energy | Rhythm | Motion |
| -------------------------------------- | -----: | -----: | -----: |
| Public booking and client self-service |      2 |      2 |      1 |
| Store panel and superadmin             |      1 |      2 |      1 |

Lower is quieter. The portal is warm and legible; the panel puts
scanning and operational density before decoration.

## 6. Interaction and accessibility

- Standalone touch targets measure at least 44 by 44 CSS pixels, and adjacent ones
  are separated enough to avoid misses.
- Focus is always visible: an outline in `--color-brand-accent` with a 2 px
  offset. The offset is required on orange controls, where that gray alone does
  not reach 3:1 against the fill.
- Selected controls expose `aria-pressed`, `aria-selected` or `aria-current`.
  Menus, forms and dialogs work with the keyboard; a dialog keeps focus inside,
  closes with Escape and returns focus.
- Loading, empty, success, disabled and error states are part of the component.
- Motion is brief, communicates a change and respects `prefers-reduced-motion`.
- Every new text and background pair of an enabled control meets WCAG AA (4.5:1
  for normal text), at **both** ends of a gradient and with its opacity applied.
  Add the pair to `src/theme/colors.contrast.test.ts`.

### The only contrast exception

| Pair                                    | Ratio  | WCAG AA           |
| --------------------------------------- | ------ | ----------------- |
| `#ffffff` on `#ff8c42` (`orange.light`) | 2.31:1 | **Does not meet** |
| `#ffffff` on `#e67e22` (`orange.dark`)  | 2.85:1 | **Does not meet** |

- **Decision:** D-20261029-01, Enrique, issue #257. **Reason:** to preserve the
  Shifty identity. Measurements: `docs/ACCESSIBILITY_EXCEPTIONS.md`.
- **Scope:** white text and icons on the brand ramp, in Shifty's own action,
  selection and brand controls, and in the portal of a store without a color.
- It covers that exact pair. It does not cover other oranges, orange text, the
  pair with reduced opacity, status colors, or any other component.
- No outline, halo or shadow is added to the text to claim a better ratio.
- These controls are never described as AA compliant. The test that pins the
  ratios documents the exception; it does not certify accessibility.
- No new exception without a decision by the owner in `docs/DECISIONES.md`.

## 7. Before building something

1. Find the component or style that already solves it, and reuse it. Two controls
   that do the same thing look the same on every screen.
2. Do not create a variant for one screen. If the shared style is wrong, the shared
   style is what gets discussed (section 8).
3. Every gradient, shadow, icon and animation explains hierarchy, state or
   identity. If it does not, remove it.
4. No invented metrics, testimonials, sections or placeholder actions. No purple
   gradients, glass effects, new glows, decorative cards or emoji as icons.
5. Keep the behavior that is not part of the request.

Evidence required to accept a visual change, as PASS or FAIL:

- the affected screens before and after, at 320, 390 and 1280 px;
- keyboard, focus, touch target and overflow checks;
- the contrast of every new pair;
- loading, empty, error and disabled states;
- `npm run check`, Jest and the build in green. A FAIL blocks the change; a check
  that could not run is reported as not run.

## 8. Changing the design system

A new color, a new token, a change of a token value, a new variant or a new
exception needs, **before** the implementation:

1. the reason, and why the current tokens do not solve it;
2. before and after images;
3. the contrast of each pair that changes;
4. the approval of the product owner, recorded in `docs/DECISIONES.md`;
5. the change made in the shared tokens, with their tests, never in one screen.

An AI agent may propose this. It may not decide it, and it may not resolve a
contrast failure by inventing a darker variant: that is what happened in Agenda
(#386), whose own orange was removed.

## 9. Design System Lock

```sh
cd frontend
npm run design:lock                       # only the lock
npm run check                             # format, lint, types and the lock
npx jest src/theme/colors.contrast.test.ts  # contrast and React/Tailwind parity
```

`npm run check` runs in the pre-commit hook and in the `standards` job of CI, and
ESLint also marks the violation in the editor. The lock lives in `design-system/`:

- `static-color-rule.mjs` finds colors in TypeScript, JSX, inline SVG and Tailwind
  classes. Comments, ids, anchors, tests and runtime values are not colors.
- `approved-palette.mjs` records every approved token with its exact value. The lock
  compares it with `colors.ts`, so a new token or variant also has to be written
  there, in plain sight of the reviewer.
- `design-lock.test.mjs` pins the brand ramp and the palette, checks that the rule rejects and
  accepts what it should, scans `src` ignoring `eslint-disable`, and checks the
  stylesheets, the HTML shells and the manifest.
- `color-exceptions.mjs` lists the colors that predate the lock, by file, exact
  value and exact count. It only shrinks. `data` is merchant data; `debt` is
  migrated when the file is touched. Adding an entry follows section 8.

What it does not see: a color assembled at runtime from pieces, a CSS color name in
an `.svg` file, in a gradient with interpolated parts, or in a constant or property whose name does not say it is a color (`const x = 'tomato'`),
raster images, and a wrong combination of valid tokens. And a file can always be
edited: someone who changes `colors.ts` and `approved-palette.mjs` together passes the
lock, so that pair in a diff means "ask for the owner's approval". Review covers those.
