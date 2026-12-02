# WhyPhy logo kit

Colors: Arizona Red `#AB0520` · Arizona Blue `#0C234B` · White `#FFFFFF`
Type: Montserrat ExtraBold. All lettering is outlined to paths, so no font loading is needed.

| File | Use |
|---|---|
| `whyphy-header-dark.svg` / `-light.svg` | Logo in the site's top nav bar. Display at 44–56px tall. `-dark` goes on a blue header, `-light` on a white one. `@2x.png` fallbacks are included. |
| `whyphy-logo-horizontal-dark.svg` / `-light.svg` | Full logo (students + card): home-page hero, footer, About page, slides, README, posters. PNGs at 400px tall. |
| `whyphy-badge.svg` | Stacked square version: social profile pictures, stickers, Discord/GroupMe avatars. |
| `favicon.svg`, `favicon.ico` | Browser tab icon (students mark only, heavier links for tiny sizes). |
| `apple-touch-icon.png` | Icon used when someone bookmarks or adds the site to a phone or tablet home screen. |
| `icon-192.png`, `icon-512.png` | Larger site icons (Android bookmarks, search results). |
| `og-image.png` | Link preview card when whyphy.app is pasted into iMessage, Slack, Discord, X, etc. |

All transparent SVGs work on any background color of the matching tone: the gap around the
red student is a true cut-out, not painted blue.

## `<head>` tags

```html
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta name="theme-color" content="#0C234B">

<meta property="og:title" content="WhyPhy">
<meta property="og:description" content="Crowdsourced Wi-Fi scores for every campus building.">
<meta property="og:url" content="https://whyphy.app">
<meta property="og:image" content="https://whyphy.app/og-image.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
```

## Header markup

```html
<a href="/" class="brand" aria-label="WhyPhy home">
  <img src="/whyphy-header-dark.svg" alt="WhyPhy" height="48">
</a>
```

Keep at least ~12px of clear space around any logo, and don't recolor, stretch, or set it below
40px tall (use the favicon mark instead at small sizes).
