"""The accounts file: a JSON object holding each account under its name. See README.md."""

import json


def load(path):
    with open(path) as file:
        return json.load(file)


def save(path, accounts):
    with open(path, "w") as file:
        json.dump(accounts, file, indent=2)
        file.write("\n")
