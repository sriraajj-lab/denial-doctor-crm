---
version: alpha
name: DenialsDoctor Operator Console
description: Calm daylight clinical-operations aesthetic for physician billing outreach and daily call execution.
---

# DenialsDoctor Operator Console Design System

## Overview

The DenialsDoctor Operator Console is a practical daily workbench built for one non-technical operator (and future clinic owners in Part 2) to see in five seconds whether signal collection is healthy and work smoothly through tonight's US practice calls. It rejects noisy marketing chrome in favor of architectural daylight surfaces, crisp typographic hierarchy, strict tabular numbers, and large single-click call outcome actions.

## Colors

Rooted in clean daylight stone-white surfaces with a deliberate clinical teal accent reserved for the single primary action per view, plus restrained semantic tones reserved strictly for live telemetry and open/closed call windows.

- **Primary (`#0D6E59`):** Deep clinical teal used exclusively for primary navigation highlights, the main daily call CTA, and focused input rings.
- **Primary Ink (`#13241F`):** High-contrast dark forest-slate for headings, practice names, quotes, and body copy (over `14:1` contrast against `#FFFFFF`).
- **Secondary (`#495B55`):** Muted slate-green for supporting metadata, time zones, and secondary body labels (meets `>= 6.5:1` WCAG AA contrast against `#FFFFFF` and `#F6F8F7`).
- **Neutral Surface (`#F6F8F7`):** Calm cool daylight paper background separating elevated `#FFFFFF` work surfaces without heavy drop shadows.
- **Card Surface (`#FFFFFF`):** Crisp white work surface bordered by hairline `#DCE3DF` dividers.
- **Warning (`#9A5B00` on `#FEF5E7`):** Amber tint strictly for paused sources, pending dead letters, or items needing human review.
- **Danger (`#B42318` on `#FEF3F2`):** Crimson strictly for blocked channels, failed health checks, or closed-lost actions.
- **Positive (`#0D6E59` on `#E8F5F1`):** Mint surface wash for "Open now" local practice windows and logged positive call outcomes.

```yaml
colors:
  primary: "#0D6E59"
  primary-hover: "#0A5847"
  primary-ink: "#13241F"
  secondary: "#495B55"
  surface-page: "#F6F8F7"
  surface-card: "#FFFFFF"
  surface-subtle: "#EFF3F1"
  border-hairline: "#DCE3DF"
  status-ok-fg: "#0D6E59"
  status-ok-bg: "#E8F5F1"
  status-warn-fg: "#9A5B00"
  status-warn-bg: "#FEF5E7"
  status-danger-fg: "#B42318"
  status-danger-bg: "#FEF3F2"
```

## Typography

A single versatile sans-serif typeface (`Plus Jakarta Sans`) across weights eliminates cognitive clutter while `font-variant-numeric: tabular-nums` keeps all funnel counts, scores, phone numbers, and IST clocks aligned vertically without adding a second or third font family.

- **Display (`<h1>`):** `28px` mobile scaling smoothly to `32px` desktop at `700` weight with tight `-0.025em` tracking.
- **Three Body Sizes Only:** `18px` section titles (`--text-lg`), `15px` primary reading & call script prose (`--text-base`), and `13px` supporting metadata/labels (`--text-sm`). Zero text below `13px` appears above the fold.

```yaml
typography:
  display:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 32px
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: -0.025em
  heading:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: -0.01em
  body:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 1.55
  label:
    fontFamily: "Plus Jakarta Sans"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 1.4
```

## Layout & Spacing

Desktop keeps a single compact top header (`<= 64px` height, scrolling cleanly without covering content), paired with `1200px` centered workspaces separated by generous whitespace and `1px` dividers. Mobile (`390px` width) stacks naturally with full-width `>= 48px` tap targets.

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  2xl: 48px
```

## Elevation & Depth

Hierarchy comes cleanly from tonal surface contrast (`#F6F8F7` page canvas vs `#FFFFFF` elevated panels) and `1px` hairline borders (`#DCE3DF`), avoiding muddy drop shadows and banning card-inside-card nesting.

## Shapes

Restrained `10px` radius for primary panels and call workspace cards, `8px` for action buttons and inputs, and clean pill radii reserved exclusively for semantic open-now/channel status indicators inside data tables and telemetry rows.

```yaml
rounded:
  none: 0px
  sm: 6px
  md: 8px
  lg: 10px
  full: 9999px
```

## Components

Interactive buttons meet WCAG/mobile `>= 48px` height (`48px` min-height), inputs pair visible `<label>` elements with clear focus outlines and native `:user-invalid` validation, and modal forms/help glossary drawers use native `<dialog>` and `popover` top-layer primitives.

```yaml
components:
  page-shell:
    backgroundColor: "{colors.surface-page}"
    textColor: "{colors.primary-ink}"
    padding: 24px
  card-panel:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.primary-ink}"
    rounded: "{rounded.lg}"
    padding: 24px
  surface-divider:
    backgroundColor: "{colors.border-hairline}"
    height: 1px
  status-ok:
    backgroundColor: "{colors.status-ok-bg}"
    textColor: "{colors.status-ok-fg}"
    rounded: "{rounded.full}"
  status-warn:
    backgroundColor: "{colors.status-warn-bg}"
    textColor: "{colors.status-warn-fg}"
    rounded: "{rounded.full}"
  status-danger:
    backgroundColor: "{colors.status-danger-bg}"
    textColor: "{colors.status-danger-fg}"
    rounded: "{rounded.full}"
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "#FFFFFF"
    rounded: "{rounded.md}"
    padding: 16px
    height: 48px
  button-primary-hover:
    backgroundColor: "{colors.primary-hover}"
  button-secondary:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.primary-ink}"
    rounded: "{rounded.md}"
    padding: 16px
    height: 48px
  button-secondary-hover:
    backgroundColor: "{colors.surface-subtle}"
    textColor: "{colors.primary-ink}"
  input-field:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.primary-ink}"
    rounded: "{rounded.md}"
    padding: 12px
    height: 48px
```

## Do's and Don'ts

- Do open directly into live Today telemetry or the active Call Desk card with zero marketing hero banner
- Do guarantee every interactive button and link has at least `48x48px` accessible touch target height on desktop and mobile
- Do transition only explicit properties (`transform`, `opacity`, `background-color`, `border-color`) over `160ms cubic-bezier(0.22, 1, 0.36, 1)` and respect `prefers-reduced-motion`
- Don't nest bordered card cages inside cards or attach decorative eyebrow labels above headings
- Don't use em dashes or cryptic internal codes (`Tier B`, `CP5`) in visible operator UI text
- Don't display any text smaller than `13px` anywhere above the fold
