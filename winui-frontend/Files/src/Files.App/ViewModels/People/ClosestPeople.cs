// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Services.MediaMind;
using Microsoft.UI.Xaml;

namespace Files.App.ViewModels.People
{
	// Who a face looks most like, best first: shown wherever the app asks who someone is.
	public sealed partial class ClosestPeople : ObservableObject
	{
		private const int Count = 5;
		private const int ExampleCount = 6;

		private readonly string libraryId;
		private readonly Func<long?, IEnumerable<TeachFaceTileViewModel>> examplesOf;
		private readonly Dictionary<string, List<TeachFaceTileViewModel>> examplesElsewhere = new(StringComparer.CurrentCultureIgnoreCase);
		// Only the latest face's answer is shown, even when the same face is asked twice quickly.
		private int load;

		private readonly bool everywhere;
		private readonly bool numberKeys;

		// everywhere: the screen has no examples of its own, so this folder's are asked for too.
		// numberKeys: the screen takes 1-5, so each name shows its number.
		public ClosestPeople(string libraryId, Func<long?, IEnumerable<TeachFaceTileViewModel>> examplesOf, bool everywhere = false, bool numberKeys = true)
		{
			this.libraryId = libraryId;
			this.examplesOf = examplesOf;
			this.everywhere = everywhere;
			this.numberKeys = numberKeys;
		}

		public ObservableCollection<TeachPickPerson> Items { get; } = [];

		private string note = string.Empty;
		public string Note
		{
			get => note;
			private set
			{
				if (SetProperty(ref note, value))
					OnPropertyChanged(nameof(NoteVisibility));
			}
		}

		public Visibility NoteVisibility => Note.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

		private string header = Strings.MediaMind_ReviewClosestHeader.GetLocalizedResource();
		public string Header
		{
			get => header;
			private set => SetProperty(ref header, value);
		}

		// except: the name the face already has, or is asked about; it is not an "or is it" answer.
		// asked: the screen names somebody above these; without that there is nothing to say "or" to.
		public async Task LoadAsync(long? faceId, string? except = null, bool asked = true)
		{
			var mine = ++load;
			Header = (asked ? Strings.MediaMind_ReviewClosestHeader : Strings.MediaMind_ClosestHeaderFirst).GetLocalizedResource();
			Items.Clear();
			Note = string.Empty;
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (faceId is not long id || engine.Api is null)
				return;
			List<TeachName> names;
			try
			{
				names = await engine.Api.Teach.ClosestAsync(libraryId, id, Count);
			}
			catch (Exception)
			{
				if (mine == load)
					Note = Strings.MediaMind_ReviewClosestFailed.GetLocalizedResource();
				return;
			}
			if (mine != load)
				return;
			foreach (var n in names.Where(n => !string.Equals(n.Name, except, StringComparison.CurrentCultureIgnoreCase)))
			{
				var person = new TeachPickPerson(n.PersonId, n.Name, numberKeys ? (Items.Count + 1).ToString() : string.Empty);
				Items.Add(person);
				_ = ShowFaceAsync(person);
			}
			if (Items.Count == 0)
				Note = Strings.MediaMind_ReviewClosestNone.GetLocalizedResource();
		}

		// A guest's examples usually live in the library that named them, not this one. Null when
		// they can't be read now (not cached: the next face of this person asks again).
		public async Task<List<TeachFaceTileViewModel>?> ElsewhereAsync(string name)
		{
			if (examplesElsewhere.TryGetValue(name, out var tiles))
				return tiles;
			var engine = Ioc.Default.GetRequiredService<IMediaMindEngineService>();
			if (engine.Api is null)
				return null;
			try
			{
				tiles = (await engine.Api.Teach.ExamplesElsewhereAsync(libraryId, name, ExampleCount, everywhere))
					.Select(e => new TeachFaceTileViewModel(e.LibraryId, e.Face)).ToList();
			}
			catch (Exception)
			{
				return null;
			}
			examplesElsewhere[name] = tiles;
			return tiles;
		}

		// One of their examples here, else one from the folder that named them.
		public async Task ShowFaceAsync(TeachPickPerson person)
		{
			var face = person.PersonId is long id ? examplesOf(id).FirstOrDefault() : null;
			face ??= (await ElsewhereAsync(person.Name))?.FirstOrDefault();
			if (face is null)
				return;
			face.EnsureThumbnail();
			person.Face = face;
		}
	}
}
