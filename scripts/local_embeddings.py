"""Loopback embeddings endpoint for the multilingual E5 benchmark (PyTorch + Transformers)."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

import torch
from transformers import AutoModel, AutoTokenizer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('weights', help='local multilingual-e5-small snapshot')
    parser.add_argument('--port', type=int, default=8137)
    parser.add_argument('--without-signature', action='store_true', help='ablation of the explicit signature field')
    args = parser.parse_args()
    torch.set_num_threads(4)
    device = 'mps' if torch.backends.mps.is_available() else 'cpu'
    tokenizer = AutoTokenizer.from_pretrained(args.weights, local_files_only=True)
    model = AutoModel.from_pretrained(args.weights, local_files_only=True).eval().to(device)

    class Handler(BaseHTTPRequestHandler):
        @torch.inference_mode()
        def do_POST(self):
            if self.path != '/v1/embeddings':
                return self.send_error(404)
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            expected_model = 'intfloat/multilingual-e5-small' + ('-no-signature' if args.without_signature else '')
            if body.get('model') != expected_model:
                return self.send_error(400, 'Unsupported model')
            texts = []
            for text in body['input']:
                passage = text.startswith('// File: ')
                if passage and args.without_signature:
                    text = '\n'.join(s for s in text.splitlines() if not s.startswith('// Signature: '))
                texts.append(('passage: ' if passage else 'query: ') + text)
            data = []
            for i in range(0, len(texts), 8):
                inputs = tokenizer(texts[i:i+8], padding=True, truncation=True, max_length=512, return_tensors='pt').to(device)
                hidden = model(**inputs).last_hidden_state
                mask = inputs.attention_mask.unsqueeze(-1)
                pooled = (hidden * mask).sum(1) / mask.sum(1)
                for vector in torch.nn.functional.normalize(pooled).tolist():
                    data.append({'index': len(data), 'embedding': vector})
            payload = json.dumps({'data': data}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    print(f'E5 ready on 127.0.0.1:{args.port} ({device})', flush=True)
    HTTPServer(('127.0.0.1', args.port), Handler).serve_forever()


if __name__ == '__main__':
    main()
