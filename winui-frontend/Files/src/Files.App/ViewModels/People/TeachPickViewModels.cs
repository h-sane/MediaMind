// Copyright (c) Files Community
// Licensed under the MIT License.

namespace Files.App.ViewModels.People
{
	// MediaMind: one name in "It's someone else", in the closest row or the searchable list.
	// PersonId is null for someone not yet a person of this folder (picking them creates them by
	// name). Face is a face of theirs to show once one is found; until then their initials show.
	public sealed partial class TeachPickPerson : ObservableObject
	{
		public long? PersonId { get; }

		public string Name { get; }

		// The key that picks them in the closest row ("1".."5"); empty in the list.
		public string KeyText { get; }

		private TeachFaceTileViewModel? face;
		public TeachFaceTileViewModel? Face
		{
			get => face;
			set => SetProperty(ref face, value);
		}

		public TeachPickPerson(long? personId, string name, string keyText = "")
		{
			PersonId = personId;
			Name = name;
			KeyText = keyText;
		}
	}

	// One folder's people in the searchable list; Key is the folder's name.
	public sealed partial class TeachPickGroup : List<TeachPickPerson>
	{
		public string Key { get; }

		public TeachPickGroup(string key, IEnumerable<TeachPickPerson> people)
			: base(people)
		{
			Key = key;
		}
	}
}
