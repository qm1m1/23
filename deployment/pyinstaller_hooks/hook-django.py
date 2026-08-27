"""Minimal Django hook for this self-contained local deployment.

PyInstaller's stock hook starts an isolated Django process.  On some Windows
Python 3.12 environments that helper does not exit after Django 6 setup,
leaving the build stuck.  The application ships its own templates and static
assets via the spec, while all Django modules are collected there explicitly.
"""

datas = []
hiddenimports = []
