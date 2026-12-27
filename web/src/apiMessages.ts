// Autor: Matheus C. Pestana — MACAPE Pesquisas e Consultoria em Tecnologia Ltda
/**
 * Mensagens fixas que a API devolve em português. Ficam marcadas aqui para o i18n:check exigir a
 * tradução; o painel as traduz com tApi() quando elas chegam idênticas. Mensagens com valores
 * variáveis (frequências, erros dos decodificadores) aparecem como vieram.
 */
import { markApi } from './i18n'

export const API_MESSAGES = [
  markApi('voz/SSTV em 145.800 FM (eventos) e APRS em 145.825'),
  markApi('RTL-SDR V4 via USB (um modo por vez)'),
  markApi('Dois dongles: ADS-B permanente + decodificadores no outro'),
  markApi('Papéis definidos na aba Receptores'),
  markApi('nenhum receptor está como principal'),
  markApi('as radiossondas já estão em outro receptor'),
  markApi('modo inválido para um receptor'),
  markApi('serial vazio ou com caracteres não aceitos: grave outro com rtl_eeprom'),
  markApi('há receptores com o mesmo serial: grave um serial diferente em cada um'),
  markApi('o mesmo receptor aparece duas vezes'),
  markApi('este papel só pode ficar em um receptor'),
  markApi('ganho fora de 0 a 60 dB'),
  markApi('frequência fora do alcance do RTL-SDR (24 a 1766 MHz)'),
  markApi('altitude da antena fora do intervalo'),
  markApi('preencha os campos obrigatórios das redes ligadas'),
  markApi('destino AIS inválido: use host:porta'),
  markApi('esta rede precisa da localização (em Config) e da altitude da antena'),
  markApi('o MLAT precisa da localização (em Config) e da altitude da antena'),
  markApi('Chave (vazia = criar uma nova)'),
  markApi('Chave de compartilhamento'),
  markApi('Código de compartilhamento'),
  markApi('Usuário'),
  markApi('Indicativo ou nome da estação'),
  markApi('Antena'),
  markApi('E-mail de contato'),
  markApi('Chave (opcional)'),
  markApi('Destinos UDP (host:porta, separados por vírgula)'),
  markApi('Identificação da estação (ex.: XX-KBWI1)'),
  markApi('o UAT precisa de outro receptor no ADS-B, que mostra os aviões dos dois'),
  markApi('indicativo inválido: use algo como W3ABC-10'),
  markApi('o passcode do APRS-IS não é o deste indicativo'),
  markApi('servidor APRS-IS inválido'),
  markApi('para anunciar o gateway no mapa, defina a localização em Config'),
  markApi('Indicativo com SSID (ex.: W3ABC-10)'),
  markApi('Passcode do APRS-IS'),
  markApi('Servidor (vazio = rotate.aprs2.net)'),
  markApi('Texto do gateway no mapa (vazio = não enviar a posição)'),
  markApi('Chave UAT, só com 978 MHz (opcional)'),
  markApi('defina a localização da estação em Config antes de procurar sondas'),
  markApi('frequência fora da faixa deste serviço'),
  markApi('taxa do Aero inválida: use 600, 1200 ou 10500'),
  markApi('o decodificador do Iridium não está na imagem: ponha IRIDIUM=1 no .env e rode ./install.sh'),
]
