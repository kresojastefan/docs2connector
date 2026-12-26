# Third-party content

The code in this repository is MIT licensed, see [LICENSE](LICENSE). To make results repeatable, the
repository also contains some API documentation and recorded API responses. They belong to others and
keep their own terms. None of it is part of the installable package.

docs2connector is not affiliated with or endorsed by any of these projects.

## API documentation, in `evals/snapshots/`

| File | Source | Licence | Copyright |
|---|---|---|---|
| `jsonplaceholder.txt` | [typicode/jsonplaceholder](https://github.com/typicode/jsonplaceholder) | MIT | Copyright (c) 2013 typicode |
| `hackernews.txt` | [HackerNews/API](https://github.com/HackerNews/API) | MIT | Copyright (c) 2025 Y Combinator Hacker News |
| `nager.txt` | [nager/Nager.Date](https://github.com/nager/Nager.Date) | MIT | Copyright (c) 2016 nager.at |
| `frankfurter.txt` | [lineofflight/frankfurter](https://github.com/lineofflight/frankfurter) | MIT | Copyright (c) Hakan Ensari |
| `pokeapi.txt` | [PokeAPI/pokeapi](https://github.com/PokeAPI/pokeapi) | BSD-3-Clause | Copyright (c) 2013-2023 Paul Hallett and PokéAPI contributors. Pokémon and Pokémon character names are trademarks of Nintendo. |
| `swapi.txt` | [Juriy/swapi](https://github.com/Juriy/swapi) | BSD-3-Clause | Copyright (c) 2015, Paul Hallett |
| `usgs.txt` | [USGS Earthquake Hazards Program](https://earthquake.usgs.gov/fdsnws/event/1/) | US public domain | |

For every other API the repository has only the address and a hash of the documentation, plus short
quotes in the specs that show where a fact came from.

## Recorded API responses, in `evals/fixtures/`

Small samples, scrubbed of credentials and email addresses, used to replay builds offline.

| API | Terms of the data |
|---|---|
| arXiv | descriptive metadata, [CC0 1.0](https://info.arxiv.org/help/api/tou.html). Thank you to arXiv for use of its open access interoperability. |
| Open-Meteo | [CC BY 4.0](https://open-meteo.com/en/license), place names from [GeoNames](https://www.geonames.org/) |
| Open Library | [no new rights claimed](https://openlibrary.org/developers/licensing) by the Internet Archive |
| USGS | US public domain |
| Hacker News | a few public items, each by its author |
| JSONPlaceholder, PokéAPI, SWAPI, Nager.Holidays, Frankfurter | from the projects listed above |

If something of yours is here and should not be, please open an issue and it will be removed.

## Licence texts

MIT:

> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

BSD-3-Clause (in PokéAPI's copy "the project" reads "PokéAPI", in SWAPI's "swapi"):

> Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:
>
> * Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
>
> * Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
>
> * Neither the name of the project nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.
>
> THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
