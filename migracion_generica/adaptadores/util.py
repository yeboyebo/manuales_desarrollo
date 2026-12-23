"""Funciones que usan varios adaptadores."""
import re


def txt(v):
    if v is None:
        return ''
    v = str(v).replace('\x00', '').strip()
    return re.sub(r'[ \t]+', ' ', v) if '  ' in v or '\t' in v else v


def num(v):
    if v is None or v == '':
        return 0.0
    return float(str(v).replace(',', '.'))


def iban_valido(iban):
    if not re.fullmatch(r'[A-Z]{2}\d{2}[A-Z0-9]{10,30}', iban) or (iban[:2] == 'ES' and len(iban) != 24):
        return False
    return int(''.join(str(int(c, 36)) for c in iban[4:] + iban[:4])) % 97 == 1


def reparte(importes, objetivo):
    """Ajusta los importes (2 decimales) para que sumen el objetivo; el redondeo va a la línea mayor."""
    res = [round(i, 2) for i in importes]
    dif = round(objetivo - sum(res), 2)
    if dif and res:
        mayor = max(range(len(res)), key=lambda i: abs(res[i]))
        res[mayor] = round(res[mayor] + dif, 2)
    return res, dif


def tipo_nif(nif):
    if re.fullmatch(r'[0-9A-Z]\d{7}[0-9A-Z]', nif):
        return 'NIF'
    return 'NIF/IVA' if re.match(r'[A-Z]{2}[0-9A-Z]{6}', nif) else 'Otro'
