Resolved·Degraded performance

Affected components

Updates

Write-up published

Resolved

On February 20, 2024, an optimization to the user experience introduced a bug with how the model processes language.

LLMs generate responses by randomly sampling words based in part on probabilities. Their “language” consists of numbers that map to tokens.

In this case, the bug was in the step where the model chooses these numbers. Akin to being lost in translation, the model chose slightly wrong numbers, which produced word sequences that made no sense. More technically, inference kernels produced incorrect results when used in certain GPU configurations.

Upon identifying the cause of this incident, we rolled out a fix and confirmed that the incident was resolved.

Thu, Feb 22, 2024, 02:02 AM

Resolved

ChatGPT is operating normally.

Wed, Feb 21, 2024, 08:14 AM(`17` hours earlier)

Monitoring

We're continuing to monitor the situation.

Wed, Feb 21, 2024, 01:59 AM(`6` hours earlier)

Identified

The issue has been identified and is being remediated now.

Wed, Feb 21, 2024, 12:47 AM(`1` hour earlier)

Investigating

We are investigating reports of unexpected responses from ChatGPT.

Wed, Feb 21, 2024, 12:40 AM
