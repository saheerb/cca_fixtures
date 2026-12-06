from groq import Groq
client = Groq()
models = client.models.list()
for m in sorted(models.data, key=lambda x: x.id):
    print(m.id)
