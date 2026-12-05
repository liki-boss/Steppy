"""Deploy the Steppy relocation desk (ADK agent) to Vertex AI Agent Engine.

Prerequisites (see README "Gemini Enterprise"):
  - Billing account upgraded to paid; Vertex AI API enabled on the project.
  - Google Cloud credentials on this machine:  gcloud auth application-default login
  - A staging bucket:  gcloud storage buckets create gs://<bucket> --location=us-central1

    .venv/Scripts/python scripts/deploy_agent_engine.py --project gen-lang-client-0821350666 \
        --bucket gs://<bucket> [--location us-central1] [--company "Acme"]

Prints the Agent Engine resource name, which is what Gemini Enterprise needs to register it.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--bucket", required=True, help="gs://... staging bucket")
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--company", default="your company")
    ap.add_argument("--test", action="store_true", help="send one test message after deploying")
    a = ap.parse_args()

    os.chdir(ROOT)                              # extra_packages are relative to the project folder
    sys.path.insert(0, str(ROOT))
    os.environ["STEPPY_USE_ADC"] = "1"          # use Google credentials, not the local express key
    os.environ["STEPPY_COMPANY"] = a.company

    import vertexai
    from vertexai import agent_engines
    from vertexai.agent_engines import AdkApp

    from steppy_agent.agent import root_agent

    vertexai.init(project=a.project, location=a.location, staging_bucket=a.bucket)
    index_files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "data").glob("bengaluru-rent-index-*.csv"))
    remote = agent_engines.create(
        agent_engine=AdkApp(agent=root_agent),
        display_name="Steppy relocation desk",
        description="Finds rental homes in Bengaluru for relocating employees and checks listings they find.",
        requirements=[
            "google-adk==2.16.0",
            "google-genai>=3.6",
            "google-cloud-aiplatform[agent_engines,adk]>=2.11",
            "httpx>=0.28",
            "python-dotenv>=1.0",
        ],
        extra_packages=["steppy", "steppy_agent", "data/snapshot.json", *index_files],
        env_vars={"STEPPY_COMPANY": a.company, "STEPPY_AGENT_MODEL": os.getenv("STEPPY_AGENT_MODEL", "gemini-3.5-flash"),
                  "GOOGLE_GENAI_USE_VERTEXAI": "true"},
    )
    print("\nDeployed. Agent Engine resource name (needed to register in Gemini Enterprise):")
    print("  " + remote.resource_name)
    if a.test:
        print("\nTest message:")
        for ev in remote.stream_query(user_id="deploy-test",
                                      message="I'm joining the Embassy Tech Village office. 2BHK, up to 40k?"):
            for p in (ev.get("content") or {}).get("parts", []):
                if p.get("text"):
                    print("  " + p["text"])


if __name__ == "__main__":
    main()
