---
name: spec-generator
description: Convierte una idea en una spec SDD aprobada (QUÉ y POR QUÉ, requisitos en EARS). Usar cuando la ruta del cambio es SDD, o para revisar una spec existente.
---

# Generador de specs

La spec es el contrato: si algo no está aquí, no se implementa.

## Proceso

1. **Lee el contexto**: `constitution.md`, `decisions.md`, `specs/README.md` y las specs
   relacionadas, para no contradecir lo ya acordado.
2. **Entrevista a la usuaria**: preguntas de **una en una**, máximo 6, esperando cada
   respuesta. Prioriza casos límite, errores y lo que queda fuera. Descarta las preguntas
   con respuesta obvia por defecto. Si pregunta "¿cómo lo harías?", vuelve al QUÉ.
3. **Numera**: siguiente número libre de tres dígitos → `specs/NNN-<slug>/spec.md`.
4. **Redacta** con `spec-template.md`, sin saltar secciones. Requisitos en EARS,
   numerados RF-1, RF-2… Cada uno verificable: si no sabes cómo comprobarlo, está mal escrito.
5. **Marca lo que no sepas** como `[NECESITA ACLARACIÓN: pregunta concreta]` y regístralo
   en `decisions.md` si es una decisión. Un hueco visible es información; una suposición
   silenciosa es deuda.
6. **Pide aprobación explícita.** Sin ella no hay plan ni código.

## Spec de algo ya construido (spec-anchored)

Si el código existe y no tiene spec, la spec se deriva del código, pero **todo
comportamiento que el agente eligió sin consultar** se lista en "Decisiones a ratificar" y
en `decisions.md`. No se presenta como acordado lo que nadie acordó.

## Reglas

- La spec dice **QUÉ** y **POR QUÉ**. Stack, archivos, esquemas, algoritmos y firmas van
  en el plan.
- "Fuera de alcance" siempre presente.
- Un requisito, una frase. Si necesitas un "y" para unir dos comportamientos, son dos.
- Sin adjetivos no medibles ("rápido", "robusto"): escribe el umbral o no lo escribas.

## Notación EARS

| Patrón | Forma | Cuándo |
|---|---|---|
| Ubicuo | EL SISTEMA \<hará\> | siempre cierto |
| Evento | CUANDO \<disparador\>, EL SISTEMA \<hará\> | responde a algo |
| Estado | MIENTRAS \<estado\>, EL SISTEMA \<hará\> | durante una condición |
| Opcional | DONDE \<característica\>, EL SISTEMA \<hará\> | solo si está presente |
| No deseado | SI \<condición\>, ENTONCES EL SISTEMA \<hará\> | errores y casos límite |

## Revisar una spec existente

No reescribas: lista, numerado, en cuatro bloques: (1) ambigüedades, (2) contradicciones,
(3) casos límite no cubiertos, (4) conflictos con la constitución. Sin soluciones hasta
que te las pidan.
