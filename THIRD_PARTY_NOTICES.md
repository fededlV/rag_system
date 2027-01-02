# Third-Party Notices

## Insurellm knowledge base

The Markdown files in `knowledge-base/` are unmodified copies of `week5/knowledge-base/` from [ed-donner/llm_engineering](https://github.com/ed-donner/llm_engineering). The company, people, salaries, and contracts they describe are fictional.

They are distributed under the following license:

```text
MIT License

Copyright (c) 2024 Ed Donner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Web interface

`make build` puts code of these packages and of their dependencies in `web/dist`, which is not in the repository or in the wheel: [React](https://github.com/facebook/react) (`react`, `react-dom`) and [react-markdown](https://github.com/remarkjs/react-markdown). The three have the MIT License, and `web/package-lock.json` has the license of every package.
