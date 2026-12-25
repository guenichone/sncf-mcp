"""Erreurs prévues, dont le message est destiné au modèle."""


class SncfError(Exception):
    """Échec anticipé, avec un message exploitable."""


class SourceError(SncfError):
    """Une source de données est injoignable ou illisible."""
