import asyncio
import httpx
import json
import uuid

BASE_URL = "http://127.0.0.1:8000"

async def test_full_flow():
    session_id = f"test_verify_{uuid.uuid4().hex[:8]}"
    print(f"Starting test for session: {session_id}")

    # 1. Check Health
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{BASE_URL}/health")
        print(f"Health check: {resp.status_code} - {resp.json()}")

        # 2. Run Council
        prompt = "A zero-latency global state synchronization protocol using biological principles like stigmergy."
        payload = {
            "session_id": session_id,
            "user_prompt": prompt,
            "project_name": "Verification Project",
            "blueprint_version": 1
        }
        print(f"Running Full Council with prompt: {prompt}")
        resp = await client.post(f"{BASE_URL}/council/run", json=payload, timeout=600.0)
        
        if resp.status_code != 200:
            print(f"Council run failed: {resp.status_code} - {resp.text}")
            return

        result = resp.json()
        print(f"Council Result Phase: {result.get('phase')}")
        if result.get('error'):
            print(f"Council Error: {result['error']}")
        
        if result.get('gap_card'):
            print(f"Gap Card generated: {result['gap_card'].get('Concept_Name')}")
        
        if result.get('blueprint_markdown'):
            print("Blueprint generated successfully.")
            
        if result.get('scope_result'):
            reports = result['scope_result'].get('reports', [])
            updated = sum(1 for r in reports if r.get('updated'))
            print(f"Evolution complete: {updated} agents updated.")
            for r in reports:
                if r.get('updated'):
                    print(f"  - {r['agent_id']}: {r['major_lesson'][:100]}...")

        # 3. Verify DNA updates in DB
        resp = await client.get(f"{BASE_URL}/dna/agents")
        agents = resp.json()
        print(f"Total agents in DNA Vault: {len(agents)}")
        
        # 4. Verify ReasoningBank retrieval
        query = "biological principles in state sync"
        payload = {"query": query, "top_k": 2}
        resp = await client.post(f"{BASE_URL}/memory/retrieve", json=payload)
        mem_results = resp.json().get("results", [])
        print(f"ReasoningBank retrieval for '{query}': {len(mem_results)} results found.")

if __name__ == "__main__":
    asyncio.run(test_full_flow())
