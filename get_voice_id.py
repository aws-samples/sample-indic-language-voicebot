import os
import csv
import requests

response = requests.get(
    "https://api.smallest.ai/waves/v1/lightning-v3.1/get_voices",
    headers={"Authorization": f"Bearer sk_498b79979287a3a9338992324823cc47"},
)
response.raise_for_status()
voices = response.json()["voices"]

# # Filter by language
# english_voices = [v for v in voices if "english" in v["tags"]["language"]]
# print(f"{len(english_voices)} English voices")

# Filter by accent
indian_voices = [v for v in voices if v["tags"].get("accent") == "indian"]

print(indian_voices)
with open("indian_voices.csv", "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["voiceId", "displayName", "language", "accent", "gender", "age", "usecases"])
    for v in indian_voices:
        tags = v.get("tags", {})
        writer.writerow([
            v.get("voiceId", ""),
            v.get("displayName", ""),
            ", ".join(tags.get("language", [])),
            tags.get("accent", ""),
            tags.get("gender", ""),
            tags.get("age", ""),
            ", ".join(tags.get("usecases", [])),
        ])

print(f"Wrote {len(indian_voices)} Indian voices to indian_voices.csv")
