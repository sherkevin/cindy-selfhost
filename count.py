def count_open(items):
    return sum(i.lower() == "open" for i in items)
