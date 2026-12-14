"""Clé API dans le Gestionnaire d'identifiants Windows (via keyring).

La clé n'est jamais ecrite dans un fichier, un journal ou un export.
"""
from __future__ import annotations

from noor.system import log

_log = log.get("credentials")

SERVICE = "NOOR_V4"
ACCOUNT = "openai_api_key"


class CredentialError(Exception):
    pass


def _keyring():
    try:
        import keyring  # noqa: PLC0415
        return keyring
    except Exception as exc:  # pragma: no cover - depend de l'installation
        raise CredentialError("Le module keyring est absent. Lance le diagnostic.") from exc


def get_api_key() -> str | None:
    """Renvoie la clé, ou None si absente ou illisible (ne leve jamais)."""
    try:
        return _keyring().get_password(SERVICE, ACCOUNT)
    except Exception:
        _log.exception("Lecture de la clé impossible")
        return None


def set_api_key(key: str) -> None:
    key = key.strip()
    if not key:
        raise CredentialError("Clé vide.")
    try:
        _keyring().set_password(SERVICE, ACCOUNT, key)
    except CredentialError:
        raise
    except Exception as exc:
        raise CredentialError("Impossible d'enregistrer la clé dans le Gestionnaire d'identifiants.") from exc


def delete_api_key() -> None:
    """Supprime la cle. Leve CredentialError si elle est toujours la apres coup (jamais d'echec muet :
    l'utilisateur doit savoir si sa cle est encore enregistree)."""
    kr = _keyring()
    try:
        kr.delete_password(SERVICE, ACCOUNT)
    except Exception as exc:
        # « cle absente » n'est pas une erreur ; tout le reste est verifie juste apres
        _log.info("Suppression de la clé : %s", type(exc).__name__)
    if get_api_key():
        _log.error("La clé est toujours enregistrée après la suppression")
        raise CredentialError("Impossible de supprimer la clé du Gestionnaire d'identifiants Windows. "
                              "Supprime « NOOR_V4 » à la main dans Panneau de configuration > "
                              "Gestionnaire d'identifiants.")


def masked(key: str | None) -> str:
    if not key:
        return "aucune clé"
    return f"{key[:3]}...{key[-4:]}" if len(key) > 10 else "***"
