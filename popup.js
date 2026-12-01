// URL do deploy na Vercel (sem barra no final)
const API_BASE = "https://comercial-bot-update1.vercel.app";
// Cole aqui o mesmo valor de API_TOKEN cadastrado na Vercel
const API_TOKEN = "xDNnWmygW6k1oD7kowHMRCpxBtQtrsgDpqdNXx2BXOM";

async function carregarDashboard() {
  const badge = document.getElementById("status-badge");
  const cardsList = document.getElementById("cards-list");
  const countHoje = document.getElementById("count-hoje");
  const countRestante = document.getElementById("count-restante");

  try {
    const response = await fetch(`${API_BASE}/api/dashboard`, {
      headers: { "X-API-Token": API_TOKEN }
    });

    if (!response.ok) {
      throw new Error(`Erro HTTP: ${response.status}`);
    }

    const data = await response.json();

    // Atualiza status de conexão
    badge.textContent = "Online";
    badge.style.background = "#dcfce7";
    badge.style.color = "#15803d";

    // Atualiza contadores
    countHoje.textContent = data.enviados_hoje ?? 0;
    countRestante.textContent = data.vagas_restantes_hoje ?? 0;

    // Renderiza lista de contatos
    if (!data.historico || data.historico.length === 0) {
      cardsList.innerHTML = '<div class="empty">Nenhum envio registrado ainda.</div>';
      return;
    }

    cardsList.innerHTML = data.historico.map(item => {
      const dataFormatada = item.data_envio
        ? new Date(item.data_envio).toLocaleTimeString("pt-BR", {
            day: "2-digit",
            month: "2-digit",
            hour: "2-digit",
            minute: "2-digit"
          })
        : "--:--";

      return `
        <div class="card">
          <div class="card-top">
            <span>${item.nome || "Nome não informado"}</span>
            <span class="card-empresa">${item.empresa || "Empresa"}</span>
          </div>
          <div class="card-cargo">${item.cargo || "Cargo não informado"}</div>
          <div class="card-data">${dataFormatada}</div>
        </div>
      `;
    }).join("");

  } catch (error) {
    console.error("Falha ao consultar dashboard:", error);
    badge.textContent = "Offline";
    badge.style.background = "#fee2e2";
    badge.style.color = "#b91c1c";
    cardsList.innerHTML = '<div class="empty">Não foi possível conectar à API na Vercel. Verifique a URL configurada.</div>';
  }
}

document.addEventListener("DOMContentLoaded", carregarDashboard);
