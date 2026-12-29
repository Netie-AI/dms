"""Past shape: an empty result is counted as one record."""


def n_records(rows):
    return len(rows) or 1


def total_cells(cells):
    return sum(v or 0 for v in cells)
