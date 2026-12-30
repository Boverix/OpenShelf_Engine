import csv

from .csv import delimited


def records(stream, reader):
    return delimited(stream, reader, delimiter="\t", quoting=csv.QUOTE_NONE)
