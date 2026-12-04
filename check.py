from count import count_open
def check():
    samples = [([], 0), (['done'], 0), (['open','done','open'], 2), (['OPEN','open','closed','Open'],1)]
    for items,expected in samples:
        original=items.copy()
        assert count_open(items)==expected, (items, expected, count_open(items))
        assert items==original
    print('4 cases passed')
if __name__=='__main__': check()
