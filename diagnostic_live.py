import asyncio
from main import main
from voice.live_session import QuotaExceeded

try:
    asyncio.run(main())
except QuotaExceeded as e:
    cause = e.__cause__
    print("\n--- DIAGNOSTIC GEMINI ---")
    print("TYPE :", type(cause).__name__)
    print("ERREUR BRUTE :", repr(cause))
    print("CODE HTTP :", getattr(cause, "code", None))
    print("STATUS :", getattr(cause, "status_code", None))
    print("MESSAGE :", str(cause))
