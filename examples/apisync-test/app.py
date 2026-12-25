"""Static scan example. This file does not need to be run."""

from openai import OpenAI

client = OpenAI()


def answer(prompt):
    return client.responses.create(model="gpt-4o-mini", input=prompt)
