"""Past shape: envelope.py called the registry with no warehouse path."""


def _landing_files():
    from dms_executor.bronze import lookup_ingest_watermarks

    return lookup_ingest_watermarks()


def _year_in_bronze():
    from dms_executor.bronze import grouped_member_map, lookup_ingest_watermarks

    grouped_member_map()
    return lookup_ingest_watermarks()
