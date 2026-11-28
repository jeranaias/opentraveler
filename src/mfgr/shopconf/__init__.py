"""The shop file: the shop's work centers, materials, processes, finishes and drafting
profile, edited on the Shop page and read by the pipeline, the API and the Carbon release.

    store.shop_path()        -> where the shop file lives (MFGR_SHOP_CONFIG, else
                                $MFGR_DATA_DIR/shop.json, else none: the demo shop)
    store.ShopFile(path)     -> load() (seeds from demo_shop() on first use), save()
    store.load_shop()        -> the one loader (mfgr.pipeline.load_shop calls it)
    validate.problems(shop)  -> server-side checks, one entry per bad field
    links                    -> which shop row a flag or question is about, and the fix
    csvio                    -> the mfgr.shopio CSV sheets, out and back in

Kept import-light: mfgr.routing.rules imports ``match`` from here.
"""
