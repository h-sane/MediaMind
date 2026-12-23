// Copyright (c) Files Community
// Licensed under the MIT License.

using Files.App.Data.Contracts;

namespace Files.App.Actions
{
	// MediaMind: right-click folders to ignore them, only the faces in them, or nothing any more.
	// The same choice as Choose folders in Who's who.
	[GeneratedRichCommand]
	sealed partial class IgnoreFolderAction : ObservableObject, IAction
	{
		private readonly IContentPageContext _context;

		public string Label
			=> Strings.MediaMind_IgnoreFolder.GetLocalizedResource();

		public string Description
			=> Strings.MediaMind_IgnoreFolderDescription.GetLocalizedResource();

		public bool IsExecutable
			=> _context.SelectedItems.Count > 0 && _context.SelectedItems.All(i => i.IsFolder && !string.IsNullOrWhiteSpace(i.ItemPath));

		public IgnoreFolderAction()
		{
			_context = Ioc.Default.GetRequiredService<IContentPageContext>();
			_context.PropertyChanged += Context_PropertyChanged;
		}

		public async Task ExecuteAsync(object? parameter = null)
		{
			var paths = _context.SelectedItems.Select(i => i.ItemPath).OfType<string>().ToList();
			if (paths.Count > 0)
				await Utils.MediaMind.FolderChoicesDialog.ChooseAsync(paths);
		}

		private void Context_PropertyChanged(object? sender, PropertyChangedEventArgs e)
		{
			if (e.PropertyName == nameof(IContentPageContext.SelectedItems))
				OnPropertyChanged(nameof(IsExecutable));
		}
	}
}
