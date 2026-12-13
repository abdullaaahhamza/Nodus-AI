"""Agent workflows built on LangGraph. Graphs depend only on injected *ports* (plain callables), so they hold no
database or framework code and can be tested with fakes. Agents draft and propose; humans approve."""
