# Api-Web-Personal
Api para servir datos a la pagina web personal

## Libro de visitas y newsletter

Endpoints públicos de escritura (el resto de la API es solo GET). La moderación
y el envío del newsletter viven en el CMS, detrás de Cloudflare Access.

| Método | Ruta | Qué hace |
| --- | --- | --- |
| GET | `/api/guestbook?page=1&limit=20` | Firmas aprobadas, de la más nueva a la más antigua: `{items, page, pages, total}`. Cada item: `id, name, website, website_label, message, reply, created_at`. |
| POST | `/api/guestbook` | JSON `{name, website?, message, human, company}`. `human` es la respuesta a "¿cuánto es tres más cuatro?" (`GUESTBOOK_ANSWER`). `company` es un honeypot: un campo oculto que debe ir vacío. La firma queda `pending` hasta aprobarla. Límite: 3 firmas por IP cada 10 min. Errores: `{ok:false, error, message}` con 400/429. |
| POST | `/api/newsletter/subscribe` | JSON `{email, company}`. Manda el correo de confirmación (doble opt-in). Siempre responde lo mismo, esté o no suscrito. |
| GET | `/api/newsletter/confirm?token=` | Página con el botón "confirmar suscripción". No confirma con GET, porque los filtros de correo abren los enlaces solos. |
| POST | `/api/newsletter/confirm?token=` | Activa la suscripción. El enlace de confirmación vence a los 7 días (410: hay que suscribirse de nuevo). |
| GET | `/api/newsletter/unsubscribe?token=` | Página con el botón "darme de baja" (no da de baja con GET, porque los filtros de correo abren los enlaces solos). |
| POST | `/api/newsletter/unsubscribe?token=` | Da de baja. También lo usan Gmail y Yahoo vía `List-Unsubscribe-Post` (RFC 8058). |

### Puesta en marcha

1. Crear las tablas (idempotente): `npx wrangler d1 execute cms --remote --file=./sql/guestbook_newsletter.sql`
2. Dar de alta `javierfuenzam.com` en Email Service (Dashboard › Email › Email Sending). Agrega registros DNS en `cf-bounce.javierfuenzam.com` (SPF y DKIM).
3. Plan: en Workers Free solo se puede mandar a direcciones verificadas de la cuenta. Para mandar a cualquier suscriptor hace falta Workers Paid (3.000 correos al mes incluidos, luego US$0,35 por 1.000).
4. Secret `IP_SALT` (clave del HMAC del hash de IP; si falta se usa `EMAIL_API_TOKEN`, y sin ninguno de los dos la API responde 500): `openssl rand -hex 32 | npx wrangler secret put IP_SALT --name web-personal-cms-api`. Opcionales: `NEWSLETTER_REPLY_TO`, `GUESTBOOK_NOTIFY_TO` (aviso de firma nueva).
5. Desplegar: `uv run pywrangler deploy`.

### Pruebas

`uv run --with fastapi --with httpx --with pytest pytest tests` (D1 falso sobre sqlite3 y binding de correo falso).
