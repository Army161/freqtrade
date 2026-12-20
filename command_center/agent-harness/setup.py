#!/usr/bin/env python3
"""setup.py for cli-anything-tcc. Install with: pip install -e ."""

from setuptools import find_namespace_packages, setup

with open("cli_anything/tcc/README.md", encoding="utf-8") as fh:
    long_description = fh.read()

setup(
    name="cli-anything-tcc",
    version="1.0.0",
    author="Army161",
    description="CLI-Anything harness for the Trading Command Center: Freqtrade bot clusters, live chart "
                "data, research, risk and the autonomous Operator agent (paper-safe). Requires a running station.",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/Army161/freqtrade",
    packages=find_namespace_packages(include=["cli_anything.*"]),
    package_data={"cli_anything.tcc": ["skills/*.md", "README.md"]},
    python_requires=">=3.10",
    install_requires=["click>=8.0.0", "prompt-toolkit>=3.0.0"],
    extras_require={"dev": ["pytest>=7"]},
    entry_points={"console_scripts": ["cli-anything-tcc=cli_anything.tcc.tcc_cli:main"]},
)
