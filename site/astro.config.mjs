// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import { BASE, COMPANION_LINKS, DOCS_SIDEBAR, REPO_URL, SITE } from './scripts/doc-pages.mjs';

const envHosts = (process.env.ASTRO_ALLOWED_HOSTS ?? '')
  .split(',')
  .map((s) => s.trim())
  .filter(Boolean);
const allowedHosts = ['localhost', '127.0.0.1', '[::1]', ...envHosts];

// GitHub Pages project site: https://jeranaias.github.io/opentraveler/
export default defineConfig({
  site: SITE,
  base: BASE,
  trailingSlash: 'always',
  build: { inlineStylesheets: 'auto' },
  // Explicit Host allowlist for preview/dev; pass ASTRO_ALLOWED_HOSTS=host1,host2 if serving on LAN.
  server: { allowedHosts },
  vite: { preview: { allowedHosts } },
  integrations: [
    starlight({
      title: 'OpenTraveler',
      description: 'CAD and BOM in; routings, 2D drawings, collision-checked 3D assemblies and floor travelers out; engineer review; release to Carbon ERP or TDP ZIP.',
      logo: { src: './src/assets/mark.svg', replacesTitle: false },
      social: [{ icon: 'github', label: 'GitHub', href: REPO_URL }],
      customCss: ['./src/styles/fonts.css', './src/styles/tokens.css', './src/styles/starlight.css'],
      // Custom src/pages/404.astro handles 404; sidebar slugs are verified against doc-pages.mjs.
      disable404Route: true,
      sidebar: [
        {
          label: 'Docs',
          items: DOCS_SIDEBAR.map(([label, slug]) => ({ label, slug: `docs/${slug}` })),
        },
        {
          label: 'Site',
          items: [
            { label: 'Overview', link: '/' },
            { label: 'Parts', link: '/parts/' },
            { label: 'Drawings', link: '/drawings/' },
            { label: 'Results', link: '/results/' },
            { label: 'Demo', link: '/demo/' },
          ],
        },
        {
          label: 'Companion',
          items: COMPANION_LINKS.map((item) => ({ ...item })),
        },
      ],
    }),
  ],
});
