from setuptools import setup

with open("README.md", "r", encoding="utf-8") as f:
    long_description = f.read()

setup(
    name="deals",
    version="2.3.2",
    description=(
        "Game deals CLI — find the best prices from Steam, "
        "Epic Games, and 30+ stores. No API key needed."
    ),
    long_description=long_description,
    long_description_content_type="text/markdown",
    py_modules=["deals"],
    python_requires=">=3.6",
    license="MIT",
    entry_points={
        "console_scripts": [
            "deals=deals:main",
        ],
    },
    extras_require={
        "tui": ["windows-curses; sys_platform == 'win32'"],
    },
    classifiers=[
        "Development Status :: 5 - Production/Stable",
        "Environment :: Console",
        "Intended Audience :: End Users/Desktop",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.6",
        "Programming Language :: Python :: 3.7",
        "Programming Language :: Python :: 3.8",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Topic :: Games/Entertainment",
        "Topic :: Utilities",
    ],
)
