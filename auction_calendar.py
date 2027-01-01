"""Read the market's confirmed auction closures locally, without fetching notices."""
import json
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


def load_closures(market, path=Path(__file__).with_name("auction-closures.json")):
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or set(data) != {"market", "notices"}
            or data["market"] != market or not isinstance(data["notices"], list)):
        raise ValueError("Invalid closure calendar or wrong market")
    result = set()
    for item in data["notices"]:
        if (not isinstance(item, dict) or set(item) != {"dates", "source"}
                or not isinstance(item["dates"], list) or not item["dates"]
                or not isinstance(item["source"], str)):
            raise ValueError("Each notice needs dates and an official source")
        url = urlsplit(item["source"])
        if (url.scheme != "https" or url.netloc not in {market, "www." + market}
                or url.path in ("", "/") or any(c.isspace() for c in item["source"])):
            raise ValueError("Expected a specific HTTPS notice on the official market site")
        for raw in item["dates"]:
            if not isinstance(raw, str):
                raise ValueError("Expected YYYY-MM-DD")
            day = date.fromisoformat(raw)
            if day.isoformat() != raw or day in result:
                raise ValueError("Expected unique YYYY-MM-DD auction dates")
            result.add(day)
    return frozenset(result)
