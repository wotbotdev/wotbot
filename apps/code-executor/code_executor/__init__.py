"""Code execution service package.

This package hosts the FastAPI-backed execution service used by wotbot for
running generated and virtual Thing handler Python, each run in a process of
its own. It is the service boundary that
``CodeExecutorClient`` targets for async code evaluation and artifact retrieval.
"""
