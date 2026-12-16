# Keys from the environment, placeholders, and unrelated strings: 0 expected matches.
import os

from openai import OpenAI

OPENAI_KEY = os.environ["OPENAI_API_KEY"]
PLACEHOLDER = "sk-..."
SKU = "sku-12345"
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
DOC_KEY = "sk-your-api-key-here"
DOC_PROJECT_KEY = "sk-proj-REPLACE_WITH_YOUR_OPENAI_KEY"
DOC_TOKEN = "ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
example_client = OpenAI(api_key="sk-ant-example-key-0000000000")
