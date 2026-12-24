import secrets


def uid():
    return secrets.token_hex(16)
