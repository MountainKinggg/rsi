"""Chat-only reference point: the official BIRD fixed prompt, one model call, no tools."""
import re
import sqlite3

TEMPLATE = """Task Overview:
You are a data science expert. Below, you are provided with a database schema and a natural language question. Your task is to understand the schema and generate a valid SQL query to answer the question.

Database Engine:
SQLite

Database Schema:
{schema}
This schema describes the database's structure, including tables, columns, primary keys, foreign keys, and any relevant relationships or constraints.

Question:
{question}

Instructions:
- Make sure you only output the information that is asked in the question. If the question asks for a specific column, make sure to only include that column in the SELECT clause, nothing more.
- The generated query should return all of the information asked in the question without any missing or extra information.
- Before generating the final SQL query, please think through the steps of how to write the query.

Output Format:
In your answer, please enclose the generated SQL query in a code block:
```sql
-- Your SQL query
```

Take a deep breath and think step by step to find the correct SQL query."""


def solve(task, llm):
    con = sqlite3.connect(f"file:{task['db_path']}?mode=ro", uri=True)
    schema = "\n\n".join(r[0] for r in con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"))
    con.close()
    question = task["question"] + ("\n" + task["evidence"] if task["evidence"] else "")
    msg = llm.chat([{"role": "user", "content": TEMPLATE.format(schema=schema, question=question)}])
    blocks = re.findall(r"```sql\s*(.*?)```", msg.get("content") or "", re.S | re.I)
    return {"sql": blocks[-1].strip() if blocks else ""}
