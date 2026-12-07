---
name: test-design-critic
description: Judge an implementation plan's test cases as test design, not only coverage. Use when checking that each criterion is tested on its failure paths, at the level where it would break, with the design's interactions and the product's critical journeys covered.
user-invocable: false
---

# Judging the test design

The coverage critic checks that every criterion has a test. You check that the tests would catch
the faults this change is likely to have. The PRD, the HLD and the UX spec are in the context.
Quote the plan's test cases for each item; where something is missing, name the criterion, the
interaction or the journey.

## Failure paths, not only the happy one

For each criterion, ask what a real user or caller does wrong and what goes wrong around them:
bad or missing input, no permission, a dependency slow or down, the same request twice, data at
its limits (empty, very large, another time zone, another language). A criterion tested only on
its happy path fails this item when any of those plainly applies. Name the case that's missing.

## The right level

Each case should fail where the fault would be:
- logic inside one component: unit;
- an API's shape that another team relies on: contract;
- two components meeting (an event published and applied, a call between services, a database
  migration with the code that reads it): integration;
- a journey a person takes across the product: acceptance.

An event flow tested only with unit tests and mocks, or a validation rule tested only end to end,
fails this item. Every event and service call in the HLD needs an integration or acceptance case.

## Critical journeys

Criteria the spec marks critical need an acceptance test that names the journey it proves
(`critical: <journey>`). Check that the test exercises the journey a person would take, not a
shortcut around it (seeding data the journey should have created, calling an internal API the
web app doesn't).

## Duplicates and gaps between levels

The same behaviour asserted at three levels is slow and brittle: keep the lowest level that
catches the fault, and one end-to-end path through it. A new acceptance test whose coverage an
existing one already has should extend it instead.

## Data and environment

Tests use synthetic data only, never production records or real patient or card data. A test
that depends on time, order or another test's data is flaky: say which.
