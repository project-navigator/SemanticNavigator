"""Optional local second-stage and translation experiments for benchmark.py."""
import torch
from transformers import AutoModelForSequenceClassification, AutoModelForSeq2SeqLM, AutoTokenizer


class SearchExperiment:
    def __init__(self, reranker, translator):
        path = reranker or translator
        self.name = ('RRF-50 + ' if reranker else 'RRF + RU/EN ') + path.name
        self.device = 'mps' if torch.backends.mps.is_available() else 'cpu'
        torch.set_num_threads(4)
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        loader = AutoModelForSequenceClassification if reranker else AutoModelForSeq2SeqLM
        self.model = loader.from_pretrained(path, local_files_only=True).eval().to(self.device)

    @torch.inference_mode()
    def expand(self, query):
        inputs = self.tokenizer(query, return_tensors='pt').to(self.device)
        translation = self.model.generate(**inputs, num_beams=1, max_new_tokens=80)
        return query + ' ' + self.tokenizer.decode(translation[0], skip_special_tokens=True)

    @torch.inference_mode()
    def rerank(self, query, matches):
        scores = []
        for i in range(0, len(matches), 8):
            batch = matches[i:i+8]
            docs = [m['relativePath'] + '\n' + m['snippet'] for m in batch]
            inputs = self.tokenizer([query] * len(batch), docs, padding=True, truncation=True,
                                    max_length=256, return_tensors='pt').to(self.device)
            scores.extend(self.model(**inputs).logits.flatten().tolist())
        return [match for _, match in sorted(zip(scores, matches, strict=True), key=lambda pair: -pair[0])]
