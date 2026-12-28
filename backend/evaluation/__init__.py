"""Offline evaluation of the support assistant against a real LLM.

Runs the real app (auth, routes, retrieval, reply checks, order tools) in-process against
its own database, so dev data is never touched. See docs/RESULTS.md for the results and
``python -m evaluation --help`` for the commands.
"""
