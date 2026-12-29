#!/usr/bin/env python3
"""Sandbox entrypoint: copy the bind receipt to /output.

The live bot (bot/main.py) runs outside the sandbox on the entrant's
own machine; the grading sandbox is offline and secret-free.
"""

import os
import shutil


def main():
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile("PREDICTED.json", "/output/PREDICTED.json")


if __name__ == "__main__":
    main()
