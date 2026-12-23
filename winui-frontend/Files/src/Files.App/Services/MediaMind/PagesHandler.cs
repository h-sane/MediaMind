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
		[GeneratedRegex(@"^/v1/(health|faces/in-file|fs/thumbnail|fs/preview"
			+ @"|libraries/[^/]+/(pending|role|inbox/ready|faces/\d+/thumbnail|duplicates/files/\d+/thumbnail"
			+ @"|teach/(faces|people|names|closest|examples-elsewhere|stats|no-faces|no-faces/folders|groups|ignored"
			+ @"|faces/\d+/(frame|in-file))))$")]
		private static partial Regex Pages();

		private readonly int port;

		public PagesHandler(HttpMessageHandler inner, int port) : base(inner)
			=> this.port = port;

		protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
		{
			if (request.Method == HttpMethod.Get && request.RequestUri is { } asked && Pages().IsMatch(asked.AbsolutePath))
			{
				request.RequestUri = new UriBuilder(asked) { Port = port }.Uri;
				try
				{
					var response = await base.SendAsync(request, cancellationToken).ConfigureAwait(false);
					if (response.StatusCode is not HttpStatusCode.MisdirectedRequest)
						return response;
					response.Dispose();
				}
				catch (HttpRequestException)
				{
					// Not there (any more): the engine answers the same question.
				}
				request.RequestUri = asked;
			}
			return await base.SendAsync(request, cancellationToken).ConfigureAwait(false);
		}
	}
}
