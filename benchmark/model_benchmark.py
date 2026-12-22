
import csv
import json
import os
import time
import urllib.request
import urllib.error
import statistics

# ==========================================
# AUTO JOB APPLIER - LOCAL LLM BENCHMARK
# ==========================================

OLLAMA = "http://localhost:11434"

MODELS = [
    "LiquidAI/lfm2.5-1.2b-instruct:q4_k_m",
    "qwen3:0.6b",
    "qwen3:1.7b",
    "ministral-3:3b",
    "phi4-mini",
    "qwen3:4b",
]

INPUT_SIZES = [4096, 8192, 16384, 32768]
OUTPUT_LIMITS = [64, 128, 256]

REPEATS = 2
NUM_CTX = 36864

RESULT_DIR = "results"
os.makedirs(RESULT_DIR, exist_ok=True)

CSV_FILE = os.path.join(
    RESULT_DIR, "model_comparison.csv"
)

# ==========================================
# REALISTIC JOB APPLICATION CONTEXT
# ==========================================

BASE_PROMPT = """
You are MARK, an autonomous job application agent.

Your responsibilities:
- Search relevant software engineering jobs.
- Evaluate job descriptions.
- Match candidate skills with requirements.
- Operate a browser using Playwright MCP.
- Fill application forms.
- Validate actions before submission.
- Request human assistance when blocked.

Candidate profile:
Role: Software Engineer / Full Stack Developer.
Experience: Java, Spring Boot, React, TypeScript,
JavaScript, Node.js, Express, SQL, MongoDB.
Projects: InterviewBuddy, dashboard applications.
Education: B.Tech Electronics and Telecommunication.

Example job:
Title: Software Development Engineer.
Skills: Java, Spring Boot, REST APIs, SQL.
Experience: 2-3 years.
Responsibilities: API development, debugging,
microservices, testing and production support.

Available MCP tools:
browser_snapshot
browser_click
browser_fill_form
browser_type
browser_wait
browser_navigate
browser_take_screenshot

Instructions:
Analyze the supplied application context.
Return a concise job application execution plan.
Generate a useful response without unnecessary explanations.
"""

# Repeated synthetic application records to
# increase input size in a controlled way.

FILLER = """
Job application record:
Company: Example Technology Company.
Position: Software Engineer.
Location: India.
Skills: Java, Spring Boot, React, SQL.
Experience: Software engineering.
Application status: In progress.
Browser state: Job description page.
Previous action: Browser snapshot completed.
Next action: Inspect available application controls.
Validation: Verify every field before submission.
Candidate preference: Product-based organization.
Resume status: Uploaded and available.
Recruitment status: Application not submitted.
Notes: Maintain task state and avoid duplicate applications.
"""

OUTPUT_INSTRUCTION = """
Produce a detailed execution trace for this synthetic
job application. Explain the next actions, validation
and possible recovery steps. Continue with useful,
non-repetitive details up to the generation limit.
"""

# ==========================================
# OLLAMA API
# ==========================================

def api_call(endpoint, payload=None):

    data = None

    if payload is not None:
        data = json.dumps(payload).encode()

    request = urllib.request.Request(
        OLLAMA + endpoint,
        data=data,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(
        request, timeout=600
    ) as response:

        return json.loads(response.read())


def get_installed_models():

    result = api_call("/api/tags")

    return {
        model["name"]: model["size"]
        for model in result.get("models", [])
    }


def format_size(size):

    if not size:
        return "Unknown"

    return f"{size / (1024**3):.2f} GB"


# ==========================================
# BUILD INPUT PROMPT
# ==========================================

def build_prompt(units):

    context = FILLER * units

    return (
        BASE_PROMPT
        + "\nAPPLICATION HISTORY:\n"
        + context
        + "\nCURRENT TASK:\n"
        + OUTPUT_INSTRUCTION
    )


# ==========================================
# RUN MODEL
# ==========================================

def run_model(model, prompt, output_limit):

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": "5m",
        "options": {
            "temperature": 0,
            "seed": 42,
            "num_ctx": NUM_CTX,
            "num_predict": output_limit
        }
    }

    start = time.perf_counter()

    result = api_call("/api/generate", payload)

    wall_time = time.perf_counter() - start

    prompt_tokens = result.get(
        "prompt_eval_count", 0
    )

    output_tokens = result.get(
        "eval_count", 0
    )

    prompt_time = (
        result.get("prompt_eval_duration", 0)
        / 1e9
    )

    generation_time = (
        result.get("eval_duration", 0)
        / 1e9
    )

    total_time = (
        result.get("total_duration", 0)
        / 1e9
    )

    load_time = (
        result.get("load_duration", 0)
        / 1e9
    )

    input_speed = (
        prompt_tokens / prompt_time
        if prompt_time else 0
    )

    output_speed = (
        output_tokens / generation_time
        if generation_time else 0
    )

    return {
        "input_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "input_tps": input_speed,
        "output_tps": output_speed,
        "prompt_sec": prompt_time,
        "generation_sec": generation_time,
        "total_sec": total_time,
        "wall_sec": wall_time,
        "load_sec": load_time,
    }


# ==========================================
# CALIBRATE ACTUAL INPUT TOKEN COUNT
# ==========================================

def calibrate_prompt(model, target):

    units = max(1, target // 20)

    best_prompt = None
    best_count = 0

    for attempt in range(7):

        prompt = build_prompt(units)

        result = run_model(
            model, prompt, 1
        )

        actual = result["input_tokens"]

        best_prompt = prompt
        best_count = actual

        difference = abs(actual - target)

        if difference <= max(8, target * 0.01):
            break

        if actual == 0:
            break

        units = max(
            0,
            round(units * target / actual)
        )

    print(
        f"  Target: {target} | "
        f"Actual: {best_count}"
    )

    return best_prompt, best_count


# ==========================================
# MAIN BENCHMARK
# ==========================================

def main():

    installed = get_installed_models()

    rows = []

    print("\nAUTO JOB APPLIER MODEL BENCHMARK")
    print("=" * 65)

    for model in MODELS:

        if model not in installed:

            print(f"\nSKIPPED: {model}")
            print(f"Pull using: ollama pull {model}")
            continue

        size = installed[model]

        print("\n" + "=" * 65)
        print("MODEL:", model)
        print("SIZE:", format_size(size))
        print("=" * 65)

        # Warm-up
        print("Warming up...")

        try:
            run_model(
                model,
                BASE_PROMPT,
                16
            )

            for input_target in INPUT_SIZES:

                print(
                    f"\nINPUT SIZE: {input_target:,}"
                )

                prompt, actual_input = (
                    calibrate_prompt(
                        model,
                        input_target
                    )
                )

                for output_limit in OUTPUT_LIMITS:

                    print(
                        f"\nOutput limit: {output_limit}"
                    )

                    measurements = []

                    for repeat in range(REPEATS):

                        try:

                            result = run_model(
                                model,
                                prompt,
                                output_limit
                            )

                            measurements.append(result)

                            print(
                                f" Run {repeat + 1}: "
                                f"Input {result['input_tps']:.1f} tok/s | "
                                f"Output {result['output_tps']:.1f} tok/s | "
                                f"Total {result['total_sec']:.2f}s | "
                                f"Generated {result['output_tokens']} tokens"
                            )

                        except Exception as error:

                            print("FAILED:", error)

                    if not measurements:
                        continue

                    # Median is more robust than one run.

                    def median(key):
                        return statistics.median(
                            x[key] for x in measurements
                        )

                    rows.append({
                        "model": model,
                        "model_size_GB": round(
                            size / (1024**3), 3
                        ),
                        "target_input_tokens": input_target,
                        "actual_input_tokens": round(
                            statistics.median(
                                x["input_tokens"]
                                for x in measurements
                            )
                        ),
                        "output_limit": output_limit,
                        "actual_output_tokens": round(
                            statistics.median(
                                x["output_tokens"]
                                for x in measurements
                            )
                        ),
                        "input_tokens_sec": round(
                            median("input_tps"), 2
                        ),
                        "output_tokens_sec": round(
                            median("output_tps"), 2
                        ),
                        "prompt_time_sec": round(
                            median("prompt_sec"), 3
                        ),
                        "generation_time_sec": round(
                            median("generation_sec"), 3
                        ),
                        "total_time_sec": round(
                            median("total_sec"), 3
                        ),
                        "wall_time_sec": round(
                            median("wall_sec"), 3
                        ),
                        "model_load_sec": round(
                            median("load_sec"), 3
                        ),
                    })

        except Exception as error:

            print("MODEL FAILED:", error)

        finally:

            # Unload model before moving to next one.
            try:
                api_call(
                    "/api/generate",
                    {
                        "model": model,
                        "keep_alive": 0
                    }
                )
            except Exception:
                pass

    # ======================================
    # EXPORT CSV
    # ======================================

    if rows:

        with open(
            CSV_FILE,
            "w",
            newline="",
            encoding="utf-8"
        ) as file:

            writer = csv.DictWriter(
                file,
                fieldnames=rows[0].keys()
            )

            writer.writeheader()
            writer.writerows(rows)

        print("\n" + "=" * 65)
        print("BENCHMARK COMPLETE")
        print("Results:", CSV_FILE)
        print("Total successful combinations:", len(rows))
        print("=" * 65)

    else:

        print("No benchmark results generated.")


if __name__ == "__main__":
    main()
