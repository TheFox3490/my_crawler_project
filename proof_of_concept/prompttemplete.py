from langchain_core.prompts import PromptTemplate
from langchain.chat_models import init_chat_model
from langchain.agents import create_agent
from pprint import pprint
from langchain_core.output_parsers import StrOutputParser

from langchain_core.output_parsers import PydanticOutputParser

# Настройка модели
model = init_chat_model(
    model="qwen/qwen3.5-35b-a3b",
    model_provider="openai",
    base_url="http://192.168.3.130:1234/v1",
    api_key="lm-studio",
)

# Define template. In this case, {country} is a variable
template = "What is the capital of {country}?"

# Create a `PromptTemplate` object using the `from_template` method
prompt = PromptTemplate.from_template(template)
# pprint(prompt.format(country = "Russia"))

chain = prompt | model | StrOutputParser()

result = chain.invoke("Russia")
print(result)