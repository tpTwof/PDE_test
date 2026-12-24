import re


def redact(text):
    return re.sub(r"[\w.+-]+@[\w.-]+|\d(?:[ -]?\d){10,18}[xX]?", "[已隐藏]", text)
