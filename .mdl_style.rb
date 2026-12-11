all

# Match mdl's built-in "default" style, then adjust these rules:
exclude_rule "fenced-code-language" # MD040
exclude_rule "first-line-h1"        # MD041
# Content tabs (=== "Web app") indent their bodies by four spaces, which mdl reads
# as indented code blocks; every code block in the docs is fenced anyway.
exclude_rule "code-block-style"     # MD046

# 120-char lines; tables are wide reference grids that can't be wrapped.
rule "MD013", line_length: 120, tables: false
rule "MD029", style: :ordered
# Allow question-mark headings (e.g. "What is DuckHaven?").
rule "MD026", punctuation: ".,;:!"
