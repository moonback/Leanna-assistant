"""Liste les modèles accessibles avec GEMINI_API_KEY qui supportent l'API Live."""
from google import genai

client = genai.Client()  # lit GEMINI_API_KEY
for m in client.models.list():
    actions = m.supported_actions or []
    if "bidiGenerateContent" in actions:
        print(m.name, "|", m.display_name)
