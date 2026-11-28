from .models.MinimalSource import MinimalSource
from collections import Counter
from math import log
import json

class Tokenizer:
    STOPWORDS_EN = {
        "a", "about", "above", "after", "again", "against", "ain", "all",
        "am", "an", "and", "any", "are", "aren", "aren't", "as", "at",
        "be", "because", "been", "before", "being", "below", "between",
        "both", "but", "by", "can", "couldn", "couldn't", "d", "did",
        "didn", "didn't", "do", "does", "doesn", "doesn't", "doing",
        "don", "don't", "down", "during", "each", "few", "for", "from",
        "further", "had", "hadn", "hadn't", "has", "hasn", "hasn't",
        "have", "haven", "haven't", "having", "he", "he'd", "he'll",
        "he's", "her", "here", "hers", "herself", "him", "himself",
        "his", "how", "i", "i'd", "i'll", "i'm", "i've", "if", "in",
        "into", "is", "isn", "isn't", "it", "it'd", "it'll", "it's",
        "its", "itself", "just", "ll", "m", "ma", "me", "mightn",
        "mightn't", "more", "most", "mustn", "mustn't", "my", "myself",
        "needn", "needn't", "no", "nor", "not", "now", "o", "of", "off",
        "on", "once", "only", "or", "other", "our", "ours", "ourselves",
        "out", "over", "own", "re", "s", "same", "shan", "shan't",
        "she", "she'd", "she'll", "she's", "should", "should've",
        "shouldn", "shouldn't", "so", "some", "such", "t", "than",
        "that", "that'll", "the", "their", "theirs", "them", "themselves",
        "then", "there", "these", "they", "they'd", "they'll", "they're",
        "they've", "this", "those", "through", "to", "too", "under",
        "until", "up", "ve", "very", "was", "wasn", "wasn't", "we",
        "we'd", "we'll", "we're", "we've", "were", "weren", "weren't",
        "what", "when", "where", "which", "while", "who", "whom", "why",
        "will", "with", "won", "won't", "wouldn", "wouldn't", "y",
        "you", "you'd", "you'll", "you're", "you've", "your", "yours",
        "yourself", "yourselves"
    }

    def tokenize(self, text: str) -> list[str]:
        tokens = []
        text = text.lower()
        splitted_text = text.split()
        for token in splitted_text:
            if token in self.STOPWORDS_EN:
                continue
            tokens.append(token)
        return tokens



class InvertedIndex:
    def __init__(self):
        self.tf: dict[int, Counter] = {}
        self.index: dict[str, set[int]] = {}
        self.docmap: dict[int, MinimalSource] = {}
        self.tokenizer: Tokenizer = Tokenizer()

    def add_document(self, doc: MinimalSource, content: str):
        doc_id = len(self.docmap)
        self.docmap[doc_id] = doc
        tokens = self.tokenizer.tokenize(content)
        self.tf[doc_id] = Counter()
        for token in tokens:
            if token not in self.index:
                self.index[token] = set()
            self.index[token].add(doc_id)
            self.tf[doc_id][token] += 1

    def get_tf(self, doc_id: int, term: str) -> int:
        return self.tf.get(doc_id, Counter())[term]

    def get_idf(self, term: str) -> float:
        total_docs = len(self.docmap)
        term_appearence = len(self.index.get(term, set()))
        return log(total_docs / term_appearence)

    def get_tfidf(self, doc_id: int, term: str) -> float:
        return self.get_tf(doc_id, term) * self.get_idf(term)

    def get_doc_score(self, doc_id: int, query: str) -> float:
        tokenized_query = self.tokenizer.tokenize(query)
        score = 0
        for token in tokenized_query:
            score += self.get_tfidf(doc_id, token)

        return score

    def retrieve(self, query: str, k: int) -> list[MinimalSource]:
        scores: list[tuple[float, MinimalSource]] = []
        for doc_id, doc in self.docmap.items():
            score: float = self.get_doc_score(doc_id, query)
            scores.append((score, doc))
        scores.sort(key=lambda d: d[0])
        results = []
        for i in range(k):
            results.append(scores[i])

        return results

    def save(self, path: str):
        tf_path = path / "tf.json"
        index_path = path / "index.json"
        docmap_path = path / "docmap.json"
        with open(tf_path, mode="w") as f:
            json.dump(
                {k: dict(v) for k, v in self.tf.items()},
                f
            )

        with open(index_path, mode="w") as f:
            json.dump(
                {k: list(v) for k, v in self.index.items()},
                f
            )
        with open(docmap_path, mode="w") as f:
            json.dump(
                {k: v.model_dump(mode="json") for k, v in self.docmap.items()},
                f
            )

    def load(self, path: str):
        tf_path = path / "tf.json"
        index_path = path / "index.json"
        docmap_path = path / "docmap.json"

        with open(tf_path, mode="w") as f:
            self.tf = {int(k): Counter(v) for k, v in json.load(f).items()}

        with open(index_path, mode="w") as f:
            self.index = {str(k): set(v) for k, v in json.load(f).items()}

        with open(docmap_path, mode="w") as f:
            self.tf = {int(k): MinimalSource.model_validate(v) for k, v in json.load(f).items()}