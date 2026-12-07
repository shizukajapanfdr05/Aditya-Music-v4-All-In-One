"""Nayi API key banane ke liye:  python3 -m stream_api.genkey"""
import secrets

print("Tumhari nayi STREAM_API_KEY:\n")
print("nx_" + secrets.token_urlsafe(24))
print("\nIse API server ke STREAM_API_KEYS mein bhi daalo, aur bot ke STREAM_API_KEY mein bhi.")
