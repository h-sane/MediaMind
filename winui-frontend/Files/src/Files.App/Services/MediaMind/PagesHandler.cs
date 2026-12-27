// Copyright (c) Files Community
// Licensed under the MIT License.

using System.Net;
using System.Net.Http;
using System.Text.RegularExpressions;

namespace Files.App.Services.MediaMind
{
	/// <summary>
	/// Sends what is on screen to the engine's second process, which nothing in the background can hold
	/// up (backend api/pages.py, where the same list lives), and to the engine itself when that process
	/// is not there.
	/// </summary>
	internal sealed partial class PagesHandler : DelegatingHandler
	{
		[GeneratedRegex(@"^/v1/(health|faces/in-file|fs/thumbnail|fs/preview|libraries|libraries/watch|people-trees|inbox/copies/\d+/thumbnail"
			+ @"|people-view/(overview|insights|person|person/places|person/faces|folders|folder-files|group-folders"
			+ @"|persons/[^/]+/\d+/thumbnail)"
			+ @"|libraries/[^/]+/(pending|role|inbox/ready|duplicates|faces/\d+/thumbnail|duplicates/files/\d+/thumbnail"
			+ @"|files/thumbnail|people-tree|persons|persons/\d+/media"
			+ @"|teach/(faces|people|names|closest|examples-elsewhere|stats|no-faces|no-faces/folders|groups|ignored"
			+ @"|faces/\d+/(frame|in-file))))$")]
		private static partial Regex Pages();

		[GeneratedRegex(@"^(POST /v1/people-view/files|POST /v1/libraries/[^/]+/(teach/examples|teach/examples/remove|pending/decisions|teach/ignored"
			+ @"|teach/ignored/restore|inbox/confirm|faces/(\d+/)?reject)"
			+ @"|PUT /v1/libraries/[^/]+/teach/people/\d+/membership|PATCH /v1/libraries/[^/]+/faces/\d+/person)$")]
		private static partial Regex Answers();

		private readonly int port;

		public PagesHandler(HttpMessageHandler inner, int port) : base(inner)
			=> this.port = port;

		protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
		{
			var reads = request.Method == HttpMethod.Get;
			if (request.RequestUri is { } asked && (reads ? Pages().IsMatch(asked.AbsolutePath) : Answers().IsMatch($"{request.Method} {asked.AbsolutePath}")))
			{
				request.RequestUri = new UriBuilder(asked) { Port = port }.Uri;
				try
				{
					var response = await base.SendAsync(request, cancellationToken).ConfigureAwait(false);
					if (response.StatusCode is not HttpStatusCode.MisdirectedRequest)
						return response;
					response.Dispose();
				}
				// An answer the user gave goes to the engine only if it never arrived there: not twice.
				catch (HttpRequestException ex) when (reads || ex.HttpRequestError is HttpRequestError.ConnectionError)
				{
					// Not there (any more): the engine does the same.
				}
				request.RequestUri = asked;
			}
			return await base.SendAsync(request, cancellationToken).ConfigureAwait(false);
		}
	}
}
