# thor ui

the shared design system for react ui @ thor. components, hooks, utils, fonts, overlays, etc.

## setup

`npm i @thor/ui` or `pnpm i @thor/ui`

import the global styles in your app's root css file:

```css
@import 'tailwindcss';
@import '@thor/ui/styles/globals.css';
```

`globals.css` includes the design-system tokens, utilities, component styles,
and default `--font-*` variable values, but does not register font files.
Import the optional font stylesheet first if your app wants CSS-managed
`@font-face` declarations:

```css
@import 'tailwindcss';
@import '@thor/ui/styles/fonts.css';
@import '@thor/ui/styles/globals.css';
```

Next.js apps should prefer `next/font/local` with the exported
`@thor/ui/fonts/*` files and map them to the same `--font-*`
variables. Apps can also provide their own `--font-*` variables while keeping
the design-system utilities from `globals.css`.

## usage

everything exports from the top level export:

```tsx
import {
  Button,
  Grid
  // whatever else!
} from '@thor/ui'
```

## local development

two ways to preview components while editing:

### component stories

stories live in `src/ui/components/*.stories.tsx` (for example
`animated-count.stories.tsx`, `badge.stories.tsx`). there is no runnable
preview server in this package: it defines no `storybook`,
`build-storybook`, or `dev` script, and the repo has no `.storybook`
config, Next.js showcase (`app/ds/`), or `vercel.json` deployment.

## publishing

```
pnpm build     # tsc → dist/ + copies css / fonts / assets
```

releases are published automatically when PRs merge to `main`. the github
workflow bumps the package version from the merged PR labels (`major`, `minor`,
or `patch`), pushes the tag, publishes to npm via trusted publishing, and
creates a [GitHub Release](https://github.com/thor726/Thor-agent/releases)
with notes from `CHANGELOG.md`.

before merging:

1. leave `package.json` at the **current published** version on `main` (CI bumps
   it after merge).
2. label the PR so the bump matches your changelog section:

| PR label | bump from `0.19.1` | changelog heading |
| --- | --- | --- |
| `patch` (default) | `0.19.2` | `## 0.15.1` |
| `minor` | `0.20.0` | `## 0.16.0` |
| `major` | `1.0.0` | `## 1.0.0` |

3. add that `## X.Y.Z` section to [`CHANGELOG.md`](./CHANGELOG.md) — release
   notes are pulled from it for npm and GitHub Releases.

the same file is rendered in Storybook under **Docs → Changelog** and shipped in
the npm tarball.

the published tarball ships `dist/`, `src/`, `README.md`, and `CHANGELOG.md`
(see `files` in `package.json`). inline source maps are embedded in `dist/` so
consumers can debug into the TypeScript source.

## deployment

there is no deployment for this package in this repo: no `vercel.json`,
no Next.js showcase, and no static Storybook build. it is consumed
in-repo as a workspace dependency (`@thor/ui`).
