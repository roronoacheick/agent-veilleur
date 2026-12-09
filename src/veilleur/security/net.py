"""Garde anti-SSRF : refuser de joindre une cible interne depuis une URL collectée.

Une source (ou une redirection depuis une source) ne doit jamais pouvoir faire sonder
par l'agent une adresse interne : loopback, réseau privé, lien-local (dont l'IP des
métadonnées cloud 169.254.169.254), multicast ou réservée. On résout le nom d'hôte et
on refuse si **une seule** des adresses obtenues n'est pas publique.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable

Resolver = Callable[[str], list[str]]


def _resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return []
    return [info[4][0] for info in infos]


def is_internal_host(host: str, *, resolve: Resolver = _resolve) -> bool:
    """``True`` si l'hôte est (ou résout vers) une adresse non publique."""
    if not host:
        return True
    candidates = [host]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        candidates = resolve(host)
        if not candidates:
            return False  # non résolu : httpx échouera normalement, pas notre rôle de juger
    for raw in candidates:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if not ip.is_global:
            return True
    return False
