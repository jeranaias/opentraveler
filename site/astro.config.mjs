// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

// GitHub Pages project site: https://jeranaias.github.io/opentraveler/
export default defineConfig({
  site: 'https://jeranaias.github.io',
  base: '/opentraveler',
  trailingSlash: 'always',
  // inline the (small) stylesheets so first paint does not wait on CSS requests
  build: { inlineStylesheets: 'always' },
  // Allow the LAN preview (astro preview --host) to answer for the build server's hostname.
  server: { allowedHosts: true },
  vite: { preview: { allowedHosts: true } },
  integrations: [
    starlight({
      title: 'OpenTraveler',
      description: 'CAD and BOM in; routings, 2D drawings, collision-checked 3D assemblies and floor travelers out; engineer review; release to Carbon ERP or TDP ZIP.',
      logo: { src: './src/assets/mark.svg', replacesTitle: false },
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/jeranaias/opentraveler' }],
      customCss: ['./src/styles/fonts.css', './src/styles/tokens.css', './src/styles/starlight.css'],
      disable404Route: true,
      sidebar: [
        {
          label: 'Docs',
          items: [
            // generated from docs/*.md by scripts/sync-docs.mjs
            { label: 'Quickstart', slug: 'docs/quickstart' },
            { label: 'Measured status', slug: 'docs/status' },
            { label: 'Assembly rigor', slug: 'docs/assembly-rigor' },
            { label: 'Assembly feasibility (ASM-13)', slug: 'docs/assembly-feasibility' },
            { label: 'Native drawing types', slug: 'docs/native-drawing-types' },
            { label: 'Pilot playbook', slug: 'docs/pilot-playbook' },
            { label: 'Shop setup', slug: 'docs/shop-setup' },
            { label: 'Exports', slug: 'docs/exports' },
            { label: 'Carbon setup', slug: 'docs/carbon' },
            { label: 'On-prem and ITAR', slug: 'docs/on-prem-itar' },
            { label: 'MCP setup', slug: 'docs/mcp' },
            { label: 'Testbench', slug: 'docs/testbench' },
            { label: 'Architecture', slug: 'docs/architecture' },
            { label: 'Roadmap', slug: 'docs/roadmap' },
            { label: 'Onshape plan', slug: 'docs/onshape-plan' },
            { label: 'Licensing', slug: 'docs/licensing' },
          ],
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
          items: [
            { label: 'Datum Site', link: 'https://jeranaias.github.io/datum/' },
            { label: 'Datum Demo', link: 'https://jeranaias.github.io/datum/demo/' },
            { label: 'Datum Docs', link: 'https://jeranaias.github.io/datum/docs/quickstart/' },
          ],
        },
      ],
    }),
  ],
});
