# LinkedIn Outreach Tracker

Sistema para registrar e enviar mensagens de prospecção a recrutadores de RH pelo LinkedIn, usando a API da Unipile. O histórico fica no Google Cloud Firestore e pode ser visto em uma extensão do Chrome.

## Componentes

- **`index.py`**: servidor FastAPI com os endpoints `POST /api/enviar` e `GET /api/dashboard`. Aplica as regras de cargo, empresa, limites diário e por empresa, e a lista de empresas que não devem ser abordadas.
- **Extensão do Chrome** (`manifest.json`, `popup.html`, `popup.js`): mostra o status do servidor, a cota do dia e os últimos envios confirmados.

## Como rodar

1. Instale as dependências:
   ```
   pip install -r requirements.txt
   ```
2. Crie o arquivo `.env` a partir de `.env.example` e preencha os valores. Comece com `SIMULAR_UNIPILE=true`.
3. Autentique no Google Cloud:
   ```
   gcloud auth application-default login
   ```
4. Suba o servidor:
   ```
   python api/index.py
   ```
   Ele fica em `http://127.0.0.1:8000`. Para conferir, abra `http://127.0.0.1:8000/api/dashboard`. A documentação dos endpoints está em `/docs`.
5. Para usar a extensão, abra `chrome://extensions`, ative o modo do desenvolvedor, clique em "Carregar sem compactação" e escolha esta pasta.

## Fluxo de envio

Cada envio passa por três etapas:

1. **Reserva:** uma transação no Firestore confere duplicidade e limites, e grava o contato como `pendente`.
2. **Envio:** a mensagem vai para a Unipile.
3. **Confirmação:** o status vira `enviado`. Se a Unipile recusar, vira `falhou` e a cota é devolvida. Se houver timeout ou erro 5xx, vira `incerto` e a cota é mantida, para evitar envio duplicado.

## Deploy na Vercel

1. Suba o projeto para o GitHub (sem o `.env`).
2. Na Vercel, **Add New Project** e importe o repositório.
3. Em **Environment Variables**, cadastre: `API_TOKEN`, `GCP_SA_JSON`, `GOOGLE_CLOUD_PROJECT`, `UNIPILE_API_KEY`, `ACCOUNT_ID`, `UNIPILE_DSN` e `SIMULAR_UNIPILE`.
4. Faça o deploy e troque `API_BASE` e `API_TOKEN` no `popup.js` pela URL e pelo token reais. Depois recarregue a extensão no Chrome.

## Segurança

- Nunca suba o `.env`. Ele já está no `.gitignore`.
- Use um `API_TOKEN` longo e aleatório. Sem ele, a API recusa todas as chamadas.
- O token fica dentro da extensão. Não compartilhe a pasta da extensão com outras pessoas.
- Use `SIMULAR_UNIPILE=true` até ter certeza de que a configuração está correta.
