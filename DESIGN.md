---
name: Chromatic Reference Studio
description: A night desk for tagging and reviewing plates, with glass drawers and a spare cyan signal.
colors:
  night-void: "#111318"
  slate-glass: "#181b22"
  raised-slate: "#20242e"
  hover-slate: "#262b38"
  hairline: "#2a3040"
  cool-paper: "#eef1f8"
  muted-slate: "#949db8"
  quiet-slate: "#69738c"
  cool-signal: "#38bdf8"
  plate-well: "#0b0d14"
  ready-green: "#4ade80"
  danger-red: "#f87171"
typography:
  title:
    fontFamily: "DM Sans, Segoe UI, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.01em"
  body:
    fontFamily: "DM Sans, Segoe UI, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: "0em"
  label:
    fontFamily: "DM Sans, Segoe UI, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.3
    letterSpacing: "0.14em"
rounded:
  sm: "6px"
  md: "8px"
  lg: "10px"
  xl: "12px"
  pill: "999px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "10px"
  lg: "12px"
components:
  button-icon:
    backgroundColor: "transparent"
    textColor: "{colors.muted-slate}"
    rounded: "{rounded.md}"
    padding: "0"
    height: "32px"
    width: "32px"
  button-icon-active:
    backgroundColor: "rgba(56, 189, 248, 0.14)"
    textColor: "{colors.cool-signal}"
    rounded: "{rounded.md}"
    padding: "0"
    height: "32px"
    width: "32px"
  button-ghost:
    backgroundColor: "{colors.raised-slate}"
    textColor: "{colors.cool-paper}"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "28px"
  button-commit:
    backgroundColor: "#3b82f6"
    textColor: "#0d1936"
    rounded: "{rounded.md}"
    padding: "0 10px"
    height: "28px"
  input:
    backgroundColor: "{colors.raised-slate}"
    textColor: "{colors.cool-paper}"
    rounded: "{rounded.md}"
    padding: "6px 8px"
    height: "28px"
  chip:
    backgroundColor: "transparent"
    textColor: "{colors.cool-signal}"
    rounded: "{rounded.pill}"
    padding: "2px 8px"
  card:
    backgroundColor: "{colors.slate-glass}"
    textColor: "{colors.cool-paper}"
    rounded: "{rounded.xl}"
    padding: "8px"
---

# Design System: Chromatic Reference Studio

## Overview

**Creative North Star: "The Night Desk"**

The studio is a glass instrument panel on a night desk. The plate is the work. Drawers, title bars, and menus float as translucent panes so the operator can tag, review, and move on without the chrome competing with the image.

Density stays tight and exact. Controls are small, quiet, and precise. Cool Signal appears only where a choice is active, a count is live, or a control is the current one. Everything else is Night Void, Slate Glass, and Cool Paper.

**Key Characteristics:**

- Glass panes over a near-black desk, with one soft drop shadow.
- A 12px operating size and tabular counts.
- Stroke icons at 16px inside 32px hit targets.
- Cyan used as a signal, never as a fill for large surfaces.

## Colors

The desk is a narrow dark ramp. One cool signal marks selection. Status greens and reds stay on saved, rejected, and privacy states.

### Primary

- **Cool Signal:** The active nav icon, the selected album or chip, telemetry, and the focus ring. It tints a surface at low opacity. It does not paint large backgrounds.

**The Signal Rule.** Cool Signal marks selection, telemetry, and the active control. If a region is not one of those, it stays on the slate ramp.

### Neutral

- **Night Void:** The desk behind every pane.
- **Slate Glass:** Floating bars, drawers, and menus. Menus mix this with transparency.
- **Raised Slate:** Inputs, ghost buttons, and the next step up from a pane.
- **Hover Slate:** The hover fill on a quiet control.
- **Hairline:** The 1px edge on panes, inputs, and icon buttons when they are active.
- **Cool Paper:** Primary text.
- **Muted Slate:** Secondary labels, counts, and idle icons.
- **Quiet Slate:** Section labels and the least important metadata.
- **Plate Well:** The well behind a plate image.

Ready green and danger red are status only. Ready green marks a saved plate. Danger red marks a destructive action and the privacy-blur eye when blur is on.

## Typography

**Body Font:** DM Sans, with Segoe UI and system-ui behind it.

**Character:** One sans, two jobs. Titles are a step heavier. Labels can be small and tracked. Counts use tabular figures.

### Hierarchy

- **Title** (600, 15px, tight tracking): The album or page name in the inner bar.
- **Body** (400, 12px, 1.45): Controls, drawer copy, and metadata. The shell is 12px.
- **Label** (500, 11px, 0.14em, uppercase): Section names such as status. Idle meta can stay sentence case at 11px without the tracking.

**The Quiet Type Rule.** Do not introduce a display face or a size above the title. The plate is the large element.

## Layout

The shell is a full-viewport grid. A 40px title bar sits above a row of floating panes, inset by 10px on the top and 12px on the sides and bottom, with 10px between panes and 12px between the sidebar and the work.

The work row is a resizable album drawer, a plate card, and a resizable inspector. The plate card is the only large region. Its thumbnails sit in a horizontal strip on the bottom edge of that card. Filter buttons sit on the far right of the album title bar and open downward.

Collapsed drawers keep a narrow rail: phone-ratio covers on the left, and a vertical stack of 32px icons on the right. Scrollbars are a thin translucent thumb with no track.

## Elevation & Depth

Depth is lifted glass. Panes separate from Night Void by a hairline and a single soft shadow. Menus add translucency so the desk shows through. Surfaces do not stack hard offset shadows.

### Shadow Vocabulary

- **Pane** (`box-shadow: 0 10px 30px rgba(0,0,0,0.4)`): The album title bar and a hovered album card.
- **Menu** (`box-shadow: 0 16px 40px rgba(0,0,0,0.35)`): A filter menu or other floating list. Pair it with a glass fill, not a second shadow.

**The Glass Lift Rule.** One soft shadow per floating pane. Translucency does the rest. A zero-offset halo or a hard block shadow does not belong on this desk.

## Shapes

Controls use a gentle 8px corner. Bars and plate frames use 10px. Cards use 12px. Chips, the brand dot, and scrollbar thumbs are full pills. Icon buttons are 32px squares. Album covers, when the drawer is collapsed, are 64 by 114, a 9:16 phone.

Hairlines are 1px and full, never a single accent bar down one side. Icons are 16px strokes at 1.5px weight, not emoji.

## Components

Precise instrument controls. Small, quiet, and exact.

### Buttons

- **Shape:** 8px corners. Icon buttons are 32px. Text buttons are 28px tall.
- **Icon:** Transparent, Muted Slate, stroke icon. Hover fills with Hover Slate and Cool Paper. Active fills with a Cool Signal tint, a Cool Signal hairline, and Cool Signal ink. Focus is a 2px Cool Signal outline, 2px outside the button.
- **Ghost:** Raised Slate fill, Hairline edge, Cool Paper text, 8px horizontal padding.
- **Commit:** The one filled action, a blue gradient from `#5ab0fb` to `#3b82f6`, with `#0d1936` text. Use it for the album update, not for ordinary choices.
- **Destructive:** Danger red hairline and a dark red fill. Label the action.

Disabled buttons drop to 35% opacity and lose the pointer.

### Chips

- **Style:** Pill, transparent, Cool Signal text, Cool Signal hairline.
- **State:** The selected chip uses the same signal treatment as an active icon. A blocked choice drops to 30% opacity and a 1px blur, and it does not accept a click.

### Cards / Containers

- **Corner Style:** 12px for album cards, 10px for the plate frame and title bar.
- **Background:** Slate Glass. Filter menus mix Slate Glass toward transparent.
- **Shadow Strategy:** Pane shadow on the title bar and on card hover. Menu shadow on dropdowns.
- **Border:** 1px Hairline.
- **Internal Padding:** 8px in a drawer or card. The shell inset is 10px and 12px.

### Inputs / Fields

- **Style:** Raised Slate fill, 1px Hairline, 8px corners, 6px by 8px padding, 28px tall.
- **Focus:** Hairline becomes Cool Signal. No extra glow.
- **Disabled:** Same 35% opacity as a disabled button.

### Navigation

The top bar is a row of 32px icon buttons: Albums, Review, Depth Tagger, Coverage. Idle is Muted Slate. Active uses the signal tint, hairline, and ink. Telemetry sits at the far right in Cool Signal, tabular, 12px, weight 600. The privacy eye uses the same icon button and turns danger red while blur is on.

### Filter menu

A 28px button in the album title bar shows the filter name in Muted Slate and the current value in Cool Paper. The menu opens under the button, right-aligned, on Slate Glass at 92% mix, with the menu shadow, 10px corners, and 6px option rows. The chosen option is Cool Signal.

### Drawer rail

A collapsed inspector is a vertical stack of 32px icon buttons, one per group the drawer holds. A collapsed album list becomes 9:16 covers. The selected cover keeps a Cool Signal hairline.

## Do's and Don'ts

### Do:

- **Do** keep Cool Signal on selection, telemetry, and the active control.
- **Do** float panes on Night Void with one soft shadow and a full hairline.
- **Do** use 16px stroke icons, 8px control corners, and tabular figures for counts.
- **Do** leave the plate as the largest region, with its thumbnails along the bottom of that card.

### Don't:

- **Don't** paint a large surface in Cool Signal.
- **Don't** add a second display typeface or a heading larger than the 15px title.
- **Don't** use a one-sided accent bar, a hard offset shadow, or emoji as icons.
- **Don't** draw a scrollbar track. The thumb is the control.
