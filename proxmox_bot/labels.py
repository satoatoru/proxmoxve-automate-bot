"""Who works on which virtual machine: a table from 'host:port' to a name."""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings

log = logging.getLogger(__name__)
SKIP = {"free", "#n/a", "name", "username", ""}


@dataclass
class Labels:
    by_endpoint: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: list[list[str]]) -> "Labels":
        """Two columns: `host:port`, then the name. Rows with no name, or 'free', are skipped."""
        table: dict[str, str] = {}
        for row in rows:
            if len(row) < 2:
                continue
            endpoint, label = row[0].strip(), row[1].strip()
            if label.lower() in SKIP or ":" not in endpoint:
                continue
            host, _, port = endpoint.rpartition(":")
            if not port.isdigit():
                continue
            table[f"{host.strip()}:{int(port)}"] = label
        return cls(table)

    def get(self, endpoint: str | None) -> str | None:
        return self.by_endpoint.get(endpoint) if endpoint else None

    def __len__(self) -> int:
        return len(self.by_endpoint)


def load_labels_csv(path: Path) -> Labels:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return Labels.from_rows(list(csv.reader(handle)))


def load_labels_sheets(settings: Settings) -> Labels:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(
        settings.service_account_file, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    if settings.delegated_user:
        creds = creds.with_subject(settings.delegated_user)
    service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    result = service.spreadsheets().values().get(
        spreadsheetId=settings.spreadsheet_id, range=settings.labels_range).execute()
    return Labels.from_rows(result.get("values", []))


def load_labels(settings: Settings) -> Labels:
    if settings.labels_source == "csv":
        return load_labels_csv(settings.labels_csv)
    if settings.labels_source == "sheets":
        return load_labels_sheets(settings)
    return Labels()
