"""Countries offered in forms, and tax numbers that can be checked."""
import re

COUNTRIES = {
    "PT": "Portugal", "ES": "Espanha", "FR": "França", "DE": "Alemanha", "AO": "Angola", "SA": "Arábia Saudita",
    "AU": "Austrália", "AT": "Áustria", "BE": "Bélgica", "BR": "Brasil", "BG": "Bulgária", "CV": "Cabo Verde",
    "CA": "Canadá", "CZ": "Chéquia", "CY": "Chipre", "HR": "Croácia", "DK": "Dinamarca", "AE": "Emirados Árabes Unidos",
    "SK": "Eslováquia", "SI": "Eslovénia", "US": "Estados Unidos", "EE": "Estónia", "FI": "Finlândia", "GR": "Grécia",
    "GW": "Guiné-Bissau", "HU": "Hungria", "IN": "Índia", "IE": "Irlanda", "IS": "Islândia", "IL": "Israel",
    "IT": "Itália", "JP": "Japão", "LV": "Letónia", "LT": "Lituânia", "LU": "Luxemburgo", "MT": "Malta",
    "MZ": "Moçambique", "NO": "Noruega", "NL": "Países Baixos", "PL": "Polónia", "GB": "Reino Unido",
    "RO": "Roménia", "ST": "São Tomé e Príncipe", "SE": "Suécia", "CH": "Suíça", "TL": "Timor-Leste", "TR": "Turquia",
    "ZZ": "Outro país",
}


def clean_tax_number(value, country):
    """The number without spaces or the country prefix, in capitals."""
    value = re.sub(r"[\s.\-]", "", value).upper()
    return value.removeprefix("PT") if country == "PT" else value


def valid_portuguese_tax_number(value):
    """Nine digits, the last of which is the check digit of the other eight."""
    if not re.fullmatch(r"(?:[1-35-9]\d|45)\d{7}", value, re.ASCII):
        return False
    remainder = sum(int(digit) * weight for digit, weight in zip(value, range(9, 1, -1))) % 11
    return int(value[8]) == (0 if remainder < 2 else 11 - remainder)
