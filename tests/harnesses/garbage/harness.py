def solve(task, llm):
    return ["not", "a", "dict"] if task["question_id"] % 2 else {"sql": "SELEKT nonsense FROM nowhere"}
