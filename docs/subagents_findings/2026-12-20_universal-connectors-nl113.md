# universal-connectors-nl113

Keywords: NL-113, DMS_UNIVERSAL_CONNECTORS, UniversalSourceCatalog, Transport, mount_if_enabled, mapper provenance

Main idea: New-files-only lane. Five read-only connectors emit one v1 catalog; a pure-AI mapper proposes ontology JSON with shim -> claude_api -> cursor_shim provenance. Flag digit 1 only. Router is not wired in app.py; tests mount it standalone. Optional drivers lazy-import. No domain maps in the mapper prompt.
