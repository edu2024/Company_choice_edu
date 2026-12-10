# Progreso

## Implementado

- Sitio corporativo HealthCore en `uis/website` con componentes React reutilizables.
- Backoffice Next.js con diseño interno y resumen visible de incidencias.
- Integración del backoffice mediante importación desde `packages/shared`.
- API de incidencias e inventario ubicada en `services/incident-api`.
- Banco de memoria, reglas del agente y skill de entrega alineados con HealthCore.

## En curso

- Pull Request y entrega del enlace en el campus de 4Geeks.

## Auditoría de rendimiento frontend (hito "performance audit")

- **Ciclo medir → analizar → corregir → volver a medir** aplicado a `uis/website` y `uis/backoffice` (servidores en producción, `next start`).
- Baseline y after con Lighthouse (4 presets) + capturas en `audit/before/` y `audit/after/` — entregables `AUDIT.md` y `REPORT.md` en la raíz.
- Correcciones puntuales aplicadas (no reescrituras):
  - Imágenes del website → `next/image` (AVIF): hero `priority` + red `loading="lazy"`; `next.config.mjs` con `remotePatterns` Unsplash. Hero 207 853 B JPEG → 9 230 B AVIF (−95 %).
  - bfcache habilitado en backoffice: fuera `force-dynamic` + fetch con `next:{revalidate:15}` en el cliente compartido (`Cache-Control: s-maxage=15, stale-while-revalidate=...`).
  - Contraste WCAG AA en ambas apps (coral/teal oscurecidos) → a11y 95/94 → 100.
  - `icon.svg` propio en cada app (elimina 404 de favicon → `errors-in-console` 0).
  - Abstracción compartida `loadOpenIncidentSummary()` + `EMPTY_INCIDENT_SUMMARY` en `packages/shared` (patrón server `useAsyncData`), quita try/catch duplicado en `uis/backoffice/app/page.tsx`.
- Resultado de métricas (móvil, mediana de 3 corridas): LCP website 2.29 s → 2.0 s; LCP backoffice 1.76 s → 1.6 s; CLS 0 en todos; FCP 0.8 s; TTFB < 30 ms. TBT móvil ruidoso (se reporta rango); desktop estable 15–18 ms / 0 ms.
- `npm run typecheck` y `npm run build` verdes en la raíz.

## Hito 8 — Guardrails del Agente (Completado)

### Resumen

Implementación completa de las 3 capas de guardrail + observabilidad para el agente LangGraph de HealthCore, siguiendo el patrón de la solución de referencia (`services/agent/guards/`).

### Capa 1 — Input Guards (`services/agent/guards/input_guards.py`)

4 comprobaciones jerárquicas de severidad:
- **Seguridad (instruction override / jailbreak)**: 16 patrones regex que detectan intentos de ignorar instrucciones, borrar identidad, "no rules", cambio de system prompt, DAN, etc. → `action="block"`, `failure_type="security"`.
- **Contenido (personal use)**: 12 patrones para tareas personales (ensayos, deberes, código, terapia, viajes, etc.). → `action="block"`, `failure_type="content"`.
- **PHI input**: 7 patrones para PHI del paciente (SSN, nombres con acentos Unicode, emails, teléfonos, etc.). → `action="block"`, `failure_type="content"`.
- **Casual / trivia**: 4 patrones para saludos/preguntas fuera de dominio. → `action="redirect"`.

### Capa 2 — External Content Isolation (`services/agent/guards/external_content.py`)

- Wraps RAG chunks en `<untrusted_source>` tags.
- Wraps tool results en `<untrusted_tool_result>` tags.
- Sanitiza patrones de suplantación del system prompt (`[SYSTEM]`→`[SYSTEM_ISOLATED]`, `role: system`→`role_isolated: system`, etc.).
- `build_system_context()` combina ambos.

### Capa 3 — Output Guards (`services/agent/guards/output_guards.py`)

- **System-prompt leakage**: 13 patrones que detectan fragmentos del prompt del sistema en la respuesta.
- **PHI leakage**: 5 patrones que detectan SSN, emails, teléfonos, números de registro médico.
- **Structural**: validación de respuesta vacía, JSON crudo, longitud.
- Todas las comprobaciones devuelven `action="block"`.

### Observabilidad (`services/agent/guards/observability.py`)

- `record_event()` thread-safe para registrar cada activación de guardrail.
- `session_summary()` devuelve contadores por tipo (security/content/structural/redirect).
- `persist_session(session_id)` guarda a JSON.

### Integración en el Grafo (`services/agent/nodes.py`, `services/agent/graph.py`)

3 nuevos nodos en el flujo del LangGraph:
1. `guard_input_node` — se ejecuta justo después de `receive_question`. Si detecta jailbreak/personal/PHI/casual, cortocircuita a END.
2. `sanitise_external_node` — se ejecuta después de `lookup_ticket_node` y antes de `synthesize_node`. Aísla contenido externo.
3. `guard_output_node` — se ejecuta después de `query_node` y `synthesize_node`. Valida la respuesta final.

### Tests (`tests/pipelines/test_guardrails_injection.py`)

- **41 tests** que cubren: input guards (override, personal, PHI, casual), external content, output guards, integración a nivel de grafo, mensajes de fallback seguros.
- Todos los tests **48/48 pasan** (incluyendo 7 tests de `test_agent_evals.py`).

## Próximos pasos

- Añadir autenticación, autorización y persistencia antes de un uso productivo.
- Incorporar nuevos KPI solo cuando exista una fuente de datos aprobada.