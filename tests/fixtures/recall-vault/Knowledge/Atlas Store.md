---
type: adr
status: accepted
decision: "Atlas の保存先に SQLite を採用する"
date: 2026-12-28
tags: [adr]
ai-first: true
---

## For future agent

This ADR records the storage choice for Atlas and the reasons behind it.

## Decision

2026-12-01 設計会議Aで Atlas の保存先を SQLite に決定。理由は運用コストの低さ。

2026-12-28 設計会議Cで SQLite の継続を確認。追加の選定理由は「オフライン運用に必要」。

## History

旧決定の理由は旧システムとの互換性。
