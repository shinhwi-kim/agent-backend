from dotenv import load_dotenv
from google import genai
from google.genai import types

from knowledge_base.policy_data import KNOWLEDGE_VECTORS, KNOWLEDGE_CHUNKS

load_dotenv()
client = genai.Client(http_options=types.HttpOptions(timeout=25000))
EMBED_MODEL = "gemini-embedding-2"

def embed(texts):
    # 글마다 Content로 감싸야 임베딩이 하나씩 나옴
    res = client.models.embed_content(
        model=EMBED_MODEL,
        contents=[types.Content(parts=[types.Part(text=t)]) for t in texts],
    )
    return [e.values for e in res.embeddings]

def similarity(a, b):
    return sum(x * y for x, y in zip(a, b))     # 길이가 1이라 내적 = 코사인 유사도


# gemini-embedding-2 기준으로 잰 값 (관련 질문 1등 0.65~0.76, 무관한 질문 1등 0.54~0.61)
TOP_MIN_SCORE = 0.63    # 1등이 이보다 낮으면 관련 규정 없음으로 본다
MIN_SCORE = 0.58        # 나머지 결과도 이보다 낮으면 버린다


def rank(query):
    # 모든 청크를 점수순으로 (기준값 적용 전)
    q = embed([f"task: search result | query: {query}"])[0]
    scored = [(similarity(q, v), c) for v, c in zip(KNOWLEDGE_VECTORS, KNOWLEDGE_CHUNKS)]
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def apply_thresholds(scored, top_k=3, top_min=TOP_MIN_SCORE, min_score=MIN_SCORE):
    if not scored or scored[0][0] < top_min:
        return []
    return [(s, c) for s, c in scored[:top_k] if s >= min_score]


def search(query, top_k=3):
    return apply_thresholds(rank(query), top_k)


if __name__ == "__main__":
    for question in ["호텔비 얼마까지 돼?", "돈 더 쓰면 어떻게 해?", "연차 언제까지 내야 해?"]:
        print("\n질문:", question)
        for score, c in search(question):
            print(f"  {score:.3f}  {c['source']}: {c['text']}")