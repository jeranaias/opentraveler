"""The shop file: the shop's work centers, materials, processes, finishes and drafting
profile, edited on the Shop page and read by the pipeline, the API and the Carbon release.

    store.shop_path()        -> where the shop file lives, resolved in this order:
                                MFGR_SHOP_CONFIG (env-injected path, wins outright),
                                else $MFGR_DATA_DIR/shop.json, else none (demo shop).
                                The first hit is cached for the process.
    store.ShopFile(path)     -> load() (seeds from seed_shop(sample=True) on first
                                use) / write(shop); write() is the mutator
    store.load_shop()        -> the one loader (mfgr.pipeline.load_shop calls it)
    validate.problems(shop)  -> server-side checks, one entry per bad field
    links                    -> which shop row a flag or question is about, and the fix
    csvio                    -> the mfgr.shopconf CSV bridge for the mfgr.shopio
                                CSV sheets, out and back in. Two stacks exist for
                                the same sheets: mfgr.shopconf.csvio (canonical for
                                work-center/material sheets) and mfgr.shopio (the
                                CLI round-trip surface); csvio is the bridge.

Security: the shop file is unauthenticated, mutable local config. Edits made on the
Shop page are not signed and are not covered by release SHA-256 provenance; review
every change with validate.problems before it feeds a release gate.

Kept import-light: mfgr.routing.rules imports ``match`` from mfgr.shopconf.match
directly; this package does not re-export it.
"""
