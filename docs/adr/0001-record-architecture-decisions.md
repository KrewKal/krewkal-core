# 1. Record architecture decisions

Date: 2026-12-21

## Status

Accepted

## Context

KrewKal is built in phases by several people and coding agents working in parallel. Decisions about trust boundaries, failure modes, licensing and formats need to survive between phases and be checkable by reviewers, including an external security reviewer.

## Decision

We record each significant decision as an Architecture Decision Record in `docs/adr/`, numbered in order, using the sections Status, Context, Decision and Consequences.

- A decision is significant if it changes a public contract, a security property, a failure mode, a data format, a dependency or the licence position.
- ADRs are not edited after acceptance except to change their status. A changed decision gets a new ADR that supersedes the old one.
- Pull requests that make such a decision include the ADR.

## Consequences

Reviewers can trace why the code is shaped the way it is. Writing an ADR adds a small cost to each significant change.
