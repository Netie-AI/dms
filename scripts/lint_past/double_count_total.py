"""Past shape: a total adds the same figure twice."""

SQL = "SELECT SUM(amount) + SUM(amount) FROM sales"


def total_of(amount):
    return amount + amount
